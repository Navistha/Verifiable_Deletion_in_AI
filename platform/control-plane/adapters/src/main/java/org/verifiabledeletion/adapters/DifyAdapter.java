package org.verifiabledeletion.adapters;

import org.springframework.jdbc.core.simple.JdbcClient;
import org.verifiabledeletion.lineage.Piece;
import org.verifiabledeletion.lineage.PieceKind;
import org.verifiabledeletion.lineage.UploadRecord;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

import java.util.ArrayList;
import java.util.List;

/**
 * Dify, written against the source of 1.20.0 (api/models/dataset.py, api/models/model.py,
 * api/tasks/batch_clean_document_task.py).
 *
 * The subject is a Dify ACCOUNT id (documents.created_by). Per document:
 *   upload_files          the original file; documents.data_source_info JSON holds "upload_file_id";
 *                         upload_files.key is the object key in Dify's storage
 *   documents             the knowledge-base document row
 *   document_segments     one row per chunk, with the full chunk text (content) and index_node_id
 *   child_chunks          smaller chunks for parent-child mode, same idea
 *   vector collection     "Vector_index_{dataset_id with _ for -}_Node", one point per segment,
 *                         metadata doc_id = index_node_id  (Dataset.gen_collection_name_by_id)
 *   embeddings            an embedding CACHE keyed by (model, hash of the text, provider). It is
 *                         shared by everyone: two users with the same sentence share one row. The
 *                         lineage graph sees that (owner count 2) and keeps it, which is correct.
 */
public class DifyAdapter implements AppAdapter {

    public static final String DB = "dify-db";
    public static final String FILES = "dify-storage";
    public static final String VECTORS = "weaviate"; // Dify's default VECTOR_STORE; change if the deployment differs
    public static final String VECTOR_PREFIX = "Vector_index"; // VECTOR_INDEX_NAME_PREFIX default

    private final JdbcClient jdbc;
    private final JsonMapper json;

    public DifyAdapter(JdbcClient jdbc, JsonMapper json) {
        this.jdbc = jdbc;
        this.json = json;
    }

    @Override
    public String app() {
        return "dify";
    }

    @Override
    public String assumedVersion() {
        return "1.20.0";
    }

    private record DocRow(String id, String datasetId, String dataSourceInfo) {
    }

    private record FileRow(String id, String key) {
    }

    private record SegmentRow(String id, String indexNodeId, String indexNodeHash) {
    }

    public static String collectionFor(String datasetId) {
        return VECTOR_PREFIX + "_" + datasetId.replace("-", "_") + "_Node";
    }

    @Override
    public List<UploadRecord> rebuild(String subjectId) {
        List<DocRow> docs = jdbc.sql("""
                        select cast(id as text) as id, cast(dataset_id as text) as dataset_id, data_source_info
                        from documents where cast(created_by as text) = :u order by created_at, id
                        """)
                .param("u", subjectId).query(DocRow.class).list();
        List<UploadRecord> uploads = new ArrayList<>();
        for (DocRow d : docs) {
            String fileId = uploadFileId(d.dataSourceInfo());
            FileRow file = fileId == null ? null : jdbc.sql(
                            "select cast(id as text) as id, key from upload_files where cast(id as text) = :f")
                    .param("f", fileId).query(FileRow.class).optional().orElse(null);

            Piece document = file != null
                    ? Piece.of(PieceKind.DOCUMENT, FILES, file.key(), null)
                    : Piece.of(PieceKind.DOCUMENT, DB, "documents/" + d.id(), null); // e.g. a Notion or website source
            List<Piece> derived = new ArrayList<>();
            if (file != null) {
                derived.add(Piece.of(PieceKind.ROW, DB, "upload_files/" + file.id(), null));
                derived.add(Piece.of(PieceKind.ROW, DB, "documents/" + d.id(), null));
            }
            String collection = collectionFor(d.datasetId());
            List<SegmentRow> segments = jdbc.sql("""
                            select cast(id as text) as id, index_node_id, index_node_hash
                            from document_segments where cast(document_id as text) = :d order by position, id
                            """)
                    .param("d", d.id()).query(SegmentRow.class).list();
            for (SegmentRow s : segments) {
                String chunk = "document_segments/" + s.id();
                derived.add(Piece.of(PieceKind.CHUNK, DB, chunk, Hashes.sha256OrNull(s.indexNodeHash())));
                if (s.indexNodeId() != null) {
                    derived.add(Piece.of(PieceKind.EMBEDDING, VECTORS, collection + "?doc_id=" + s.indexNodeId(), null)
                            .derivedFrom(chunk));
                }
                if (s.indexNodeHash() != null) {
                    derived.add(Piece.of(PieceKind.CACHE_ENTRY, DB, "embeddings?hash=" + s.indexNodeHash(), null)
                            .derivedFrom(chunk));
                }
            }
            List<SegmentRow> children = jdbc.sql("""
                            select cast(id as text) as id, index_node_id, index_node_hash
                            from child_chunks where cast(document_id as text) = :d order by position, id
                            """)
                    .param("d", d.id()).query(SegmentRow.class).list();
            for (SegmentRow c : children) {
                String chunk = "child_chunks/" + c.id();
                derived.add(Piece.of(PieceKind.CHUNK, DB, chunk, Hashes.sha256OrNull(c.indexNodeHash())));
                if (c.indexNodeId() != null) {
                    derived.add(Piece.of(PieceKind.EMBEDDING, VECTORS, collection + "?doc_id=" + c.indexNodeId(), null)
                            .derivedFrom(chunk));
                }
            }
            uploads.add(new UploadRecord(subjectId, document, derived));
        }
        return uploads;
    }

    private String uploadFileId(String dataSourceInfo) {
        if (dataSourceInfo == null || dataSourceInfo.isBlank()) {
            return null;
        }
        try {
            JsonNode node = json.readTree(dataSourceInfo).get("upload_file_id");
            return node == null || node.isNull() ? null : node.asString();
        } catch (RuntimeException e) {
            return null; // Dify itself treats unreadable data_source_info as empty
        }
    }

    @Override
    public List<String> knownGaps() {
        return List.of(
                "dataset_keyword_tables: one JSON per dataset mapping keywords to index_node_ids of many users; needs a partial update, not a delete",
                "images inside segments (upload_files referenced from segment content and segment_attachment_bindings) are not followed yet",
                "conversation messages and message_files can quote retrieved chunks; not linked to the document",
                "summaries and Q&A pairs generated from segments (doc_form qa_model) live in the same segment rows; covered only as segments");
    }
}
