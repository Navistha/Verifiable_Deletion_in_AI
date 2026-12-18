package org.verifiabledeletion.refapp.ingest;

import org.verifiabledeletion.refapp.lineage.LineageUnavailableException;
import org.verifiabledeletion.refapp.lineage.SubjectBeingDeletedException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;
import org.verifiabledeletion.refapp.embed.Embedder;
import org.verifiabledeletion.refapp.lineage.LineageClient;
import org.verifiabledeletion.refapp.lineage.LineageUpload;
import org.verifiabledeletion.refapp.lineage.LineageUpload.Piece;
import org.verifiabledeletion.refapp.store.CacheStore;
import org.verifiabledeletion.refapp.store.DocumentRepository;
import org.verifiabledeletion.refapp.store.ObjectStore;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.Clock;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.List;
import java.util.UUID;

/**
 * One upload, start to finish. The order of the steps is the whole point of this class:
 *
 *   1. prepare   cut into chunks, hash, embed. No side effects yet, so a failure here
 *                (Ollama down, empty file) leaves nothing behind.
 *   2. LINEAGE   tell the control plane every piece we are ABOUT to write, with its exact
 *                location. If it refuses (the user is being deleted) or is unreachable, stop.
 *   3. write     MinIO (file) -> PostgreSQL (rows, one transaction) -> Redis (preview).
 *
 * "Write-ahead lineage": the graph is written BEFORE the data. If step 3 fails halfway,
 * the graph lists a few pieces that do not exist; a later deletion just finds them
 * NOT_FOUND, which is harmless. The other order (data first) could leave data the graph
 * does not know about, which no deletion would ever find. We choose the safe mistake.
 */
@Service
public class UploadService {

    private static final Logger log = LoggerFactory.getLogger(UploadService.class);
    private static final int PREVIEW_CHARS = 300;

    /** Store names: must match the control plane's vd.bus.stores, and java2's handlers. */
    public static final String MINIO = "minio";
    public static final String POSTGRES = "postgres";
    public static final String PGVECTOR = "pgvector";
    public static final String REDIS = "redis";

    private final Chunker chunker;
    private final Embedder embedder;
    private final LineageClient lineage;
    private final ObjectStore objects;
    private final DocumentRepository documents;
    private final CacheStore cache;
    private final TransactionTemplate tx;
    private final Clock clock;

    public UploadService(Chunker chunker, Embedder embedder, LineageClient lineage, ObjectStore objects,
                         DocumentRepository documents, CacheStore cache, TransactionTemplate tx, Clock clock) {
        this.chunker = chunker;
        this.embedder = embedder;
        this.lineage = lineage;
        this.objects = objects;
        this.documents = documents;
        this.cache = cache;
        this.tx = tx;
        this.clock = clock;
    }

    public record Uploaded(UUID documentId, int chunks, List<Piece> lineage) {
    }

    public Uploaded upload(String subjectId, String filename, byte[] content) {
        if (subjectId == null || subjectId.isBlank()) {
            throw new IllegalArgumentException("subjectId is required");
        }
        String text = decodeText(content);

        // ---- 1. prepare (no side effects)
        UUID documentId = UUID.randomUUID();
        String objectKey = "documents/" + documentId; // no user id in the key: keys show up in logs and listings
        List<String> chunkTexts = chunker.split(text);
        // Contract 11 permits 10,000 derived pieces, two per chunk plus a row and preview.
        if (chunkTexts.size() > 4_999) {
            throw new IllegalArgumentException("file produces too many chunks for a single upload");
        }
        List<float[]> vectors = embedder.embed(chunkTexts);
        List<UUID> chunkIds = new ArrayList<>();
        List<UUID> embeddingIds = new ArrayList<>();
        for (int i = 0; i < chunkTexts.size(); i++) {
            chunkIds.add(UUID.randomUUID());
            embeddingIds.add(UUID.randomUUID());
        }
        String documentLocator = objects.bucket() + "/" + objectKey;
        String previewKey = CacheStore.previewKey(documentId.toString());

        // ---- 2. lineage, BEFORE any write
        List<Piece> derived = new ArrayList<>();
        derived.add(new Piece("ROW", POSTGRES, Locators.row("ref_document", documentId), sha256(content), null));
        for (int i = 0; i < chunkTexts.size(); i++) {
            String chunkLocator = Locators.row("ref_chunk", chunkIds.get(i));
            derived.add(new Piece("CHUNK", POSTGRES, chunkLocator, sha256(chunkTexts.get(i)), null));
            derived.add(new Piece("EMBEDDING", PGVECTOR, Locators.row("ref_embedding", embeddingIds.get(i)), null, chunkLocator));
        }
        derived.add(new Piece("CACHE_ENTRY", REDIS, previewKey, null, null));
        Piece document = new Piece("DOCUMENT", MINIO, documentLocator, sha256(content), null);
        // The graph commits independently over HTTP. Keep the upload lock until the last
        // write and SQL commit, so deletion cannot scan a location before we fill it.
        try {
            tx.executeWithoutResult(status -> {
                if (!documents.beginUpload(subjectId)) {
                    throw new SubjectBeingDeletedException(subjectId);
                }
                lineage.record(new LineageUpload(subjectId, document, derived));
                objects.put(objectKey, content, "text/plain; charset=utf-8");
                Instant now = clock.instant();
                documents.insertDocument(documentId, subjectId, filename == null ? "upload.txt" : filename, objectKey,
                        sha256(content), now);
                for (int i = 0; i < chunkTexts.size(); i++) {
                    documents.insertChunk(chunkIds.get(i), documentId, i, chunkTexts.get(i), sha256(chunkTexts.get(i)));
                    documents.insertEmbedding(embeddingIds.get(i), chunkIds.get(i), embedder.modelName(), vectors.get(i));
                }
                int end = text.offsetByCodePoints(0, Math.min(PREVIEW_CHARS, text.codePointCount(0, text.length())));
                cache.putPreview(documentId.toString(), text.substring(0, end));
            });
        } catch (SubjectBeingDeletedException | LineageUnavailableException e) {
            throw e;
        } catch (RuntimeException e) {
            log.warn("Storage failed for upload {} ({})", documentId, e.getClass().getSimpleName());
            throw new StorageUnavailableException("storage failure during upload. Check recorded lineage before resubmitting", e);
        }

        log.info("Stored document {} as {} chunk(s); {} lineage piece(s) recorded",
                documentId, chunkTexts.size(), derived.size() + 1);
        List<Piece> all = new ArrayList<>();
        all.add(document);
        all.addAll(derived);
        return new Uploaded(documentId, chunkTexts.size(), all);
    }

    /** Only UTF-8 text files for now (.txt, .md). PDF and Word parsing are out of scope. */
    static String decodeText(byte[] content) {
        if (content == null || content.length == 0) {
            throw new IllegalArgumentException("the file is empty");
        }
        var decoder = StandardCharsets.UTF_8.newDecoder();
        try {
            String text = decoder.decode(java.nio.ByteBuffer.wrap(content)).toString();
            if (text.indexOf('\0') >= 0) {
                throw new IllegalArgumentException("the file looks binary; only UTF-8 text is supported");
            }
            if (text.isBlank()) {
                throw new IllegalArgumentException("the file has no text");
            }
            return text;
        } catch (java.nio.charset.CharacterCodingException e) {
            throw new IllegalArgumentException("the file is not UTF-8 text; only .txt and .md are supported");
        }
    }

    static String sha256(String text) {
        return sha256(text.getBytes(StandardCharsets.UTF_8));
    }

    static String sha256(byte[] bytes) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }
}
