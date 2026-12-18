package org.verifiabledeletion.adapters;

import org.springframework.jdbc.core.simple.JdbcClient;
import org.verifiabledeletion.lineage.Piece;
import org.verifiabledeletion.lineage.PieceKind;
import org.verifiabledeletion.lineage.UploadRecord;

import java.util.ArrayList;
import java.util.List;

/**
 * Open WebUI, written against the source of v0.13.5 (backend/open_webui/models/files.py,
 * models/knowledge.py, routers/retrieval.py).
 *
 * What its records give us, per uploaded file:
 *   file                  one row per upload; file.user_id is the owner; file.path is where the bytes are;
 *                         file.data holds the EXTRACTED TEXT of the whole file (a second full copy, in the DB)
 *   vector collection     "file-{file.id}": the file's chunks + embeddings, metadata file_id = file.id
 *   knowledge_file        links the file into knowledge bases; each knowledge base has its OWN
 *                         vector collection named by knowledge.id, holding ANOTHER copy of the
 *                         file's chunks (metadata file_id = file.id)
 *
 * Vector locators are "delete by filter": "{collection}?file_id={id}" (see LOCATORS.md).
 */
public class OpenWebUiAdapter implements AppAdapter {

    public static final String DB = "owui-db";
    public static final String FILES = "owui-files";
    public static final String VECTORS = "chroma"; // Open WebUI's default VECTOR_DB; change if the deployment differs

    private final JdbcClient jdbc;

    public OpenWebUiAdapter(JdbcClient jdbc) {
        this.jdbc = jdbc;
    }

    @Override
    public String app() {
        return "openwebui";
    }

    @Override
    public String assumedVersion() {
        return "v0.13.5";
    }

    private record FileRow(String id, String hash, String path) {
    }

    private record KnowledgeLink(String id, String knowledgeId) {
    }

    @Override
    public List<UploadRecord> rebuild(String subjectId) {
        List<FileRow> files = jdbc.sql("select id, hash, path from file where user_id = :u order by created_at, id")
                .param("u", subjectId).query(FileRow.class).list();
        List<UploadRecord> uploads = new ArrayList<>();
        for (FileRow f : files) {
            String hash = Hashes.sha256OrNull(f.hash());
            // The bytes. path is a local path or an s3:// / gs:// URL, depending on STORAGE_PROVIDER.
            Piece document = Piece.of(PieceKind.DOCUMENT, FILES, f.path() != null ? f.path() : "file/" + f.id(), hash);
            List<Piece> derived = new ArrayList<>();
            String row = "file/" + f.id();
            derived.add(Piece.of(PieceKind.ROW, DB, row, null)); // includes data.content: the full extracted text
            derived.add(Piece.of(PieceKind.EMBEDDING, VECTORS, "file-" + f.id() + "?file_id=" + f.id(), null));
            List<KnowledgeLink> links = jdbc.sql("select id, knowledge_id from knowledge_file where file_id = :f order by id")
                    .param("f", f.id()).query(KnowledgeLink.class).list();
            for (KnowledgeLink link : links) {
                derived.add(Piece.of(PieceKind.ROW, DB, "knowledge_file/" + link.id(), null));
                derived.add(Piece.of(PieceKind.EMBEDDING, VECTORS, link.knowledgeId() + "?file_id=" + f.id(), null));
            }
            uploads.add(new UploadRecord(subjectId, document, derived));
        }
        return uploads;
    }

    @Override
    public List<String> knownGaps() {
        return List.of(
                "chats: message history (chat.chat JSON) can quote retrieved chunks and file content; not linked to file ids",
                "memories and notes the user typed are user data but not uploads; out of scope for upload lineage",
                "web-search and URL loads are stored as collections without a file row",
                "the chunk-level ids inside each vector collection are not in the SQL database; deletion is by file_id filter");
    }
}
