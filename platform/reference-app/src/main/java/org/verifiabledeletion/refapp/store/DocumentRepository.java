package org.verifiabledeletion.refapp.store;

import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Repository;

import java.sql.Timestamp;
import java.time.Instant;
import java.util.List;
import java.util.UUID;

/** SQL for the reference app's three tables (schema refapp). */
@Repository
public class DocumentRepository {

    private final JdbcClient jdbc;

    public DocumentRepository(JdbcClient jdbc) {
        this.jdbc = jdbc;
    }

    public void insertDocument(UUID id, String subjectId, String filename, String objectKey, String sha256, Instant now) {
        jdbc.sql("""
                        insert into ref_document (id, subject_id, filename, object_key, sha256, created_at)
                        values (:id, :subject, :filename, :key, :sha, :now)
                        """)
                .param("id", id).param("subject", subjectId).param("filename", filename)
                .param("key", objectKey).param("sha", sha256).param("now", Timestamp.from(now))
                .update();
    }

    public void insertChunk(UUID id, UUID documentId, int seq, String text, String sha256) {
        jdbc.sql("insert into ref_chunk (id, document_id, seq, text, sha256) values (:id, :doc, :seq, :text, :sha)")
                .param("id", id).param("doc", documentId).param("seq", seq).param("text", text).param("sha", sha256)
                .update();
    }

    public void insertEmbedding(UUID id, UUID chunkId, String model, float[] vector) {
        // pgvector accepts a vector written as text, '[0.1,0.2,...]', cast with ::vector.
        jdbc.sql("insert into ref_embedding (id, chunk_id, model, embedding) values (:id, :chunk, :model, cast(:v as vector))")
                .param("id", id).param("chunk", chunkId).param("model", model).param("v", literal(vector))
                .update();
    }

    public record DocumentRow(UUID id, String subjectId, String filename, String objectKey, String sha256, Instant createdAt) {
    }

    public List<DocumentRow> documentsOf(String subjectId) {
        return jdbc.sql("select * from ref_document where subject_id = :s order by created_at")
                .param("s", subjectId).query(DocumentRow.class).list();
    }

    public record Hit(UUID chunkId, UUID documentId, String filename, String text, double distance) {
    }

    /**
     * The k chunks of this subject's documents closest to the query vector.
     * "<=>" is pgvector's cosine distance: 0 = same direction, 2 = opposite.
     * The join through ref_chunk and ref_document is what limits search to the user's own files;
     * the embedding row alone does not know whose it is.
     */
    public List<Hit> search(String subjectId, float[] query, int k) {
        return jdbc.sql("""
                        select c.id as chunk_id, d.id as document_id, d.filename, c.text,
                               e.embedding <=> cast(:q as vector) as distance
                        from ref_embedding e
                        join ref_chunk c on c.id = e.chunk_id
                        join ref_document d on d.id = c.document_id
                        where d.subject_id = :s
                        order by distance
                        limit :k
                        """)
                .param("q", literal(query)).param("s", subjectId).param("k", k)
                .query(Hit.class).list();
    }

    public int count(String table, String idColumn, UUID id) {
        if (!List.of("ref_document", "ref_chunk", "ref_embedding").contains(table)) {
            throw new IllegalArgumentException(table);
        }
        return jdbc.sql("select count(*) from " + table + " where " + idColumn + " = :id")
                .param("id", id).query(Integer.class).single();
    }

    static String literal(float[] v) {
        StringBuilder sb = new StringBuilder(v.length * 10).append('[');
        for (int i = 0; i < v.length; i++) {
            if (i > 0) {
                sb.append(',');
            }
            sb.append(v[i]);
        }
        return sb.append(']').toString();
    }

    /** The control plane takes the exclusive counterpart in the same PostgreSQL database. */
    public boolean beginUpload(String subject) {
        return jdbc.sql("select pg_try_advisory_xact_lock_shared(hashtextextended(:subject, 78104))")
                .param("subject", subject).query(Boolean.class).single();
    }
}
