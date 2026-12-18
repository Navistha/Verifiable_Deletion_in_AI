package org.verifiabledeletion.adapters;

import org.springframework.jdbc.core.simple.JdbcClient;
import org.verifiabledeletion.lineage.Piece;
import org.verifiabledeletion.lineage.PieceKind;
import org.verifiabledeletion.lineage.UploadRecord;

import java.util.ArrayList;
import java.util.List;

/**
 * RAGFlow, written against the source of v1.0.0 (internal/entity/document.go, file.go,
 * dataset.go; internal/service/chunk_types.go IndexName; service/document/document_upload.go).
 *
 * The subject is a RAGFlow user id (document.created_by). Per document:
 *   object storage        bucket = knowledge base id, object = document.location
 *   document              the row (MySQL)
 *   chunks + vectors      in the search engine (Elasticsearch / Infinity / OceanBase), index
 *                         "ragflow_{tenant_id}", each chunk tagged doc_id = document.id. The
 *                         vector is a field of the chunk, so one piece covers both.
 *   file, file2document   the file-manager entry that may point at the same document
 *
 * Important: MySQL only stores chunk_num, not chunk ids. The chunks are findable only through
 * the search engine's doc_id field, so the locator is a delete-by-query: "ragflow_{tenant}?doc_id={id}".
 */
public class RagflowAdapter implements AppAdapter {

    public static final String DB = "ragflow-db";
    public static final String FILES = "ragflow-minio";
    public static final String INDEX = "search-index";

    private final JdbcClient jdbc;

    public RagflowAdapter(JdbcClient jdbc) {
        this.jdbc = jdbc;
    }

    @Override
    public String app() {
        return "ragflow";
    }

    @Override
    public String assumedVersion() {
        return "v1.0.0";
    }

    private record DocRow(String id, String kbId, String location, String tenantId) {
    }

    private record FileLink(String linkId, String fileId, String parentId, String location) {
    }

    public static String indexFor(String tenantId) {
        return "ragflow_" + tenantId;
    }

    @Override
    public List<UploadRecord> rebuild(String subjectId) {
        List<DocRow> docs = jdbc.sql("""
                        select d.id, d.kb_id, d.location, k.tenant_id
                        from document d join knowledgebase k on k.id = d.kb_id
                        where d.created_by = :u
                        order by d.create_time, d.id
                        """)
                .param("u", subjectId).query(DocRow.class).list();
        List<UploadRecord> uploads = new ArrayList<>();
        for (DocRow d : docs) {
            Piece document = d.location() != null
                    ? Piece.of(PieceKind.DOCUMENT, FILES, d.kbId() + "/" + d.location(), null)
                    : Piece.of(PieceKind.DOCUMENT, DB, "document/" + d.id(), null);
            List<Piece> derived = new ArrayList<>();
            derived.add(Piece.of(PieceKind.ROW, DB, "document/" + d.id(), null));
            derived.add(Piece.of(PieceKind.CHUNK, INDEX, indexFor(d.tenantId()) + "?doc_id=" + d.id(), null));
            List<FileLink> links = jdbc.sql("""
                            select fd.id as link_id, f.id as file_id, f.parent_id, f.location
                            from file2document fd join file f on f.id = fd.file_id
                            where fd.document_id = :d order by fd.id
                            """)
                    .param("d", d.id()).query(FileLink.class).list();
            for (FileLink l : links) {
                derived.add(Piece.of(PieceKind.ROW, DB, "file2document/" + l.linkId(), null));
                derived.add(Piece.of(PieceKind.ROW, DB, "file/" + l.fileId(), null));
                // A file uploaded through the file manager is stored under its folder (parent_id) as bucket.
                if (l.location() != null && !(l.parentId() + "/" + l.location()).equals(d.kbId() + "/" + d.location())) {
                    derived.add(Piece.of(PieceKind.OBJECT, FILES, l.parentId() + "/" + l.location(), null));
                }
            }
            uploads.add(new UploadRecord(subjectId, document, derived));
        }
        return uploads;
    }

    @Override
    public List<String> knownGaps() {
        return List.of(
                "GraphRAG / RAPTOR / mind-map outputs are built per knowledge base from MANY documents; they are shared, derived content with no per-document row",
                "document thumbnails (document.thumbnail) are in the row itself; covered by the ROW piece",
                "chat sessions (conversation) can quote retrieved chunks; not linked to the document",
                "document.content_hash is not SHA-256, so no content hash is reported");
    }
}
