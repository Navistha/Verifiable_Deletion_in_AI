package org.verifiabledeletion.lineage;

import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.transaction.annotation.Transactional;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import java.util.stream.Collectors;

/**
 * The lineage graph's operations, in the order they happen in a subject's life:
 *
 *   1. recordUpload  - at upload: link subject -> document -> chunks -> embeddings ...
 *   2. freeze        - when a deletion request arrives: refuse further uploads
 *   3. plan          - before deleting: find every piece, split exclusive vs shared
 *   4. cleanup       - after VERIFIED completion: remove the subject's nodes, leave a tombstone
 *
 * The graph is read in step 3 BEFORE anything is deleted, because once the document is
 * gone nothing else points to its chunks and embeddings.
 */
public class LineageService {

    private final JdbcClient jdbc;
    private final Pseudonymizer pseudonymizer;

    public LineageService(JdbcClient jdbc, Pseudonymizer pseudonymizer) {
        this.jdbc = jdbc;
        this.pseudonymizer = pseudonymizer;
    }

    // ---------------------------------------------------------------- 1. record

    @Transactional
    public void recordUpload(UploadRecord upload) {
        long subject = upsertSubject(upload.subjectId());
        // isFrozen LOCKS the subject row until this upload commits. A deletion request for the same
        // subject waits in freeze() until then, so its plan always sees this upload's pieces.
        if (isFrozen(subject)) {
            throw new SubjectFrozenException(upload.subjectId());
        }
        long document = upsertNode(upload.document());
        link(subject, document);

        // Remember each piece's node id by locator so derivedFrom can find its parent.
        Map<String, Long> idsByLocator = new HashMap<>();
        idsByLocator.put(upload.document().locator(), document);
        for (Piece piece : upload.derived()) {
            if (idsByLocator.containsKey(piece.locator())) {
                throw new IllegalArgumentException("Each locator must be unique within one upload");
            }
            Long parent = piece.derivedFrom() == null ? Long.valueOf(document) : idsByLocator.get(piece.derivedFrom());
            if (parent == null) {
                throw new IllegalArgumentException(
                        "Piece " + piece.locator() + " says it was derived from " + piece.derivedFrom()
                                + ", which is not in this upload (list parents before children)");
            }
            long id = upsertNode(piece);
            idsByLocator.put(piece.locator(), id);
            link(parent, id);
        }
    }

    // ---------------------------------------------------------------- 2. freeze

    /**
     * Marks the subject as being deleted, so {@link #recordUpload} refuses new data for it.
     *
     * The subject node is created if it does not exist yet. That closes a race: without it, an
     * upload for a never-seen subject could commit just after an "empty" plan and survive the
     * deletion. With it, the upload and the freeze collide on the same row and run one after the other.
     *
     * @return true if the subject already had a node (we had seen it before), false if it was new
     */
    @Transactional
    public boolean freeze(String subjectId) {
        // Never wait here. An uploader may need a control-plane connection to record lineage.
        boolean locked = jdbc.sql("select pg_try_advisory_xact_lock(hashtextextended(:subject, 78104))")
                .param("subject", subjectId).query(Boolean.class).single();
        if (!locked) {
            throw new UploadInProgressException();
        }
        boolean known = jdbc.sql("select count(*) from lineage_node where kind = 'SUBJECT' and store = '' and locator = :subject")
                .param("subject", subjectId).query(Integer.class).single() > 0;
        long subject = upsertSubject(subjectId);
        jdbc.sql("update lineage_node set frozen_at = coalesce(frozen_at, now()) where id = :id")
                .param("id", subject).update();
        // An uploader attaching an existing node must finish first or see this freeze.
        lockReachableNodes(subjectId);
        return known;
    }

    // ---------------------------------------------------------------- 3. plan

    /** Every piece reachable from the subject, with how many subjects own each one. */
    @Transactional(readOnly = true)
    public List<LineageEntry> reachable(String subjectId) {
        // Two recursive walks, written as SQL recursive CTEs:
        //   reach:  from the subject DOWN to every descendant
        //   owners: from each descendant back UP to every ancestor; SUBJECT ancestors are its owners
        return jdbc.sql("""
                        with recursive reach(id) as (
                            select e.child_id
                            from lineage_edge e
                            join lineage_node s on s.id = e.parent_id
                            where s.kind = 'SUBJECT' and s.store = '' and s.locator = :subject
                          union
                            select e.child_id
                            from lineage_edge e
                            join reach r on e.parent_id = r.id
                        ),
                        up(node_id, ancestor_id) as (
                            select r.id, r.id from reach r
                          union
                            select u.node_id, e.parent_id
                            from up u
                            join lineage_edge e on e.child_id = u.ancestor_id
                        )
                        select n.id, n.kind, n.store, n.locator, n.content_hash,
                               (select count(distinct u.ancestor_id)
                                  from up u
                                  join lineage_node a on a.id = u.ancestor_id and a.kind = 'SUBJECT'
                                 where u.node_id = n.id) as owner_count
                        from lineage_node n
                        where n.id in (select id from reach)
                        order by n.store, n.kind, n.locator
                        """)
                .param("subject", subjectId)
                .query((rs, row) -> new LineageEntry(
                        rs.getLong("id"),
                        PieceKind.valueOf(rs.getString("kind")),
                        rs.getString("store"),
                        rs.getString("locator"),
                        rs.getString("content_hash"),
                        rs.getInt("owner_count")))
                .list();
    }

    /** Splits the reachable pieces into "delete, grouped by store" and "keep, shared". */
    @Transactional(readOnly = true)
    public DeletionPlan plan(String subjectId) {
        Map<String, List<LineageEntry>> toDelete = new LinkedHashMap<>();
        List<LineageEntry> kept = new ArrayList<>();
        for (LineageEntry entry : reachable(subjectId)) {
            if (entry.exclusive()) {
                toDelete.computeIfAbsent(entry.store(), s -> new ArrayList<>()).add(entry);
            } else {
                kept.add(entry);
            }
        }
        return new DeletionPlan(subjectId, toDelete, kept);
    }

    /** Serialize overlapping cleanups, then refresh owner counts under READ COMMITTED.
     * The request transaction holds these locks through verification and graph cleanup.
     */
    @Transactional(propagation = org.springframework.transaction.annotation.Propagation.MANDATORY)
    public List<LineageEntry> lockForCompletion(String subjectId) {
        lockReachableNodes(subjectId);
        return reachable(subjectId);
    }

    private void lockReachableNodes(String subjectId) {
        List<Long> ids = reachable(subjectId).stream().map(LineageEntry::nodeId).toList();
        if (ids.isEmpty()) {
            return;
        }
        jdbc.sql("select id from lineage_node where id in (:ids) order by id for update")
                .param("ids", ids).query(Long.class).list();
    }

    // ---------------------------------------------------------------- 4. cleanup

    /**
     * Called only after the request is VERIFIED. Removes the subject and every node only it
     * owned (edges go with them via ON DELETE CASCADE) and writes one tombstone.
     * Calling it twice for the same request does nothing the second time (idempotent).
     */
    @Transactional
    public void cleanup(String subjectId, UUID requestId) {
        cleanup(subjectId, requestId, plan(subjectId).toDelete().values().stream()
                .flatMap(List::stream).map(LineageEntry::nodeId).collect(Collectors.toSet()), true);
    }

    /**
     * Partial cleanup: removes only the nodes in {@code removeIds} (which must be pieces this
     * subject owns alone). Used when some pieces are still retained by a retention rule, or when
     * a follow-up request deleted only the pieces an earlier request had to keep.
     *
     * If nothing the subject owns alone survives, this is the full cleanup above. Otherwise:
     *   - every surviving piece is linked DIRECTLY to the subject, so it stays reachable even when
     *     the document or chunk it hung under was removed (otherwise it would be orphaned, and no
     *     later request could find it);
     *   - if {@code disownShared}, the subject's direct edges to shared pieces are dropped, so it no
     *     longer counts as an owner of them (what a full cleanup does by removing the subject). A
     *     follow-up request that only finishes earlier retained pieces passes false: shared data
     *     the subject uploaded since then is still the subject's;
     *   - the subject is unfrozen: the deletion is over, new uploads are allowed again.
     */
    @Transactional
    public void cleanup(String subjectId, UUID requestId, Set<Long> removeIds, boolean disownShared) {
        boolean alreadyDone = jdbc.sql("select count(*) from lineage_tombstone where request_id = :rid")
                .param("rid", requestId)
                .query(Integer.class).single() > 0;
        if (alreadyDone) {
            return;
        }
        DeletionPlan plan = plan(subjectId);
        List<Long> exclusive = plan.toDelete().values().stream().flatMap(List::stream).map(LineageEntry::nodeId).toList();
        List<Long> removed = exclusive.stream().filter(removeIds::contains).toList();
        List<Long> survivors = exclusive.stream().filter(id -> !removeIds.contains(id)).toList();

        if (survivors.isEmpty()) {
            if (!removed.isEmpty()) {
                jdbc.sql("delete from lineage_node where id in (:ids)").param("ids", removed).update();
            }
            jdbc.sql("delete from lineage_node where kind = 'SUBJECT' and store = '' and locator = :subject")
                    .param("subject", subjectId).update();
        } else {
            long subject = upsertSubject(subjectId);
            for (Long survivor : survivors) {
                link(subject, survivor);
            }
            List<Long> shared = plan.keptShared().stream().map(LineageEntry::nodeId).toList();
            if (disownShared && !shared.isEmpty()) {
                jdbc.sql("delete from lineage_edge where parent_id = :s and child_id in (:shared)")
                        .param("s", subject).param("shared", shared).update();
            }
            if (!removed.isEmpty()) {
                jdbc.sql("delete from lineage_node where id in (:ids)").param("ids", removed).update();
            }
            jdbc.sql("update lineage_node set frozen_at = null where id = :id").param("id", subject).update();
        }
        jdbc.sql("""
                        insert into lineage_tombstone (subject_pseudonym, request_id, nodes_removed, nodes_kept_shared)
                        values (:p, :rid, :removed, :kept)
                        """)
                .param("p", pseudonymizer.pseudonym(subjectId))
                .param("rid", requestId)
                .param("removed", removed.size())
                .param("kept", plan.keptShared().size())
                .update();
    }

    // ---------------------------------------------------------------- helpers

    private long upsertSubject(String subjectId) {
        return upsert("SUBJECT", "", subjectId, null);
    }

    private long upsertNode(Piece piece) {
        return upsert(piece.kind().name(), piece.store(), piece.locator(), piece.contentHash());
    }

    /** Insert the node if new, otherwise reuse the existing one. Returns its id either way. */
    private long upsert(String kind, String store, String locator, String contentHash) {
        Optional<Long> inserted = jdbc.sql("""
                        insert into lineage_node (kind, store, locator, content_hash)
                        values (:kind, :store, :locator, :hash)
                        on conflict do nothing
                        returning id
                        """)
                .param("kind", kind).param("store", store).param("locator", locator).param("hash", contentHash)
                .query(Long.class).optional();
        if (inserted.isPresent()) {
            return inserted.get();
        }
        // Keep exact locator comparison even when the unique index uses a digest.
        long id = jdbc.sql("""
                        select id from lineage_node
                        where kind = :kind and store = :store and locator = :locator for update
                        """)
                .param("kind", kind).param("store", store).param("locator", locator)
                .query(Long.class).single();
        if ("SUBJECT".equals(kind)) {
            return id;
        }
        // A different subject could otherwise attach to an item after dispatch. The row
        // lock also serializes this check with the planning transaction's target locks.
        boolean frozenOwner = jdbc.sql("""
                        with recursive ancestors(id) as (
                            select cast(:id as bigint)
                            union
                            select e.parent_id from lineage_edge e join ancestors a on a.id = e.child_id
                        )
                        select exists(select 1 from ancestors a join lineage_node n on n.id = a.id
                                      where n.kind = 'SUBJECT' and n.frozen_at is not null)
                        """)
                .param("id", id).query(Boolean.class).single();
        if (frozenOwner) {
            throw new UploadInProgressException();
        }
        if (contentHash != null) {
            int updated = jdbc.sql("""
                            update lineage_node set content_hash = :hash
                            where id = :id and (content_hash is null or content_hash = :hash)
                            """)
                    .param("id", id).param("hash", contentHash).update();
            if (updated != 1) {
                throw new IllegalArgumentException("Conflicting content hash. Use a new locator for a new version.");
            }
        }
        return id;
    }

    private void link(long parent, long child) {
        jdbc.sql("insert into lineage_edge (parent_id, child_id) values (:p, :c) on conflict do nothing")
                .param("p", parent).param("c", child).update();
    }

    private boolean isFrozen(long subjectNodeId) {
        return jdbc.sql("select frozen_at is not null from lineage_node where id = :id for update")
                .param("id", subjectNodeId).query(Boolean.class).single();
    }
}
