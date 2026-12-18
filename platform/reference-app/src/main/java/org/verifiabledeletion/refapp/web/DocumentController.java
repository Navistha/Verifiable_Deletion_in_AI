package org.verifiabledeletion.refapp.web;

import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RequestPart;
import org.springframework.web.bind.annotation.ResponseStatus;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.multipart.MultipartFile;
import org.verifiabledeletion.refapp.embed.Embedder;
import org.verifiabledeletion.refapp.ingest.UploadService;
import org.verifiabledeletion.refapp.store.DocumentRepository;

import java.io.IOException;
import java.util.List;

/**
 * The app's API (no login: the user id is a parameter, because this is a test bench, not a product).
 *
 *   POST /api/documents   multipart: subjectId, file (UTF-8 .txt/.md)   201 / 400 / 409 / 503
 *   GET  /api/documents?subjectId=u1                                     the user's files
 *   GET  /api/search?subjectId=u1&q=...&k=5                              closest chunks of the user's files
 *
 * Try it:
 *   curl -F subjectId=u1 -F file=@notes.txt localhost:8110/api/documents
 *   curl "localhost:8110/api/search?subjectId=u1&q=rabbit"
 */
@RestController
@RequestMapping("/api")
public class DocumentController {

    private final UploadService uploads;
    private final DocumentRepository documents;
    private final Embedder embedder;

    public DocumentController(UploadService uploads, DocumentRepository documents, Embedder embedder) {
        this.uploads = uploads;
        this.documents = documents;
        this.embedder = embedder;
    }

    @PostMapping(path = "/documents", consumes = MediaType.MULTIPART_FORM_DATA_VALUE)
    @ResponseStatus(HttpStatus.CREATED)
    public UploadService.Uploaded upload(@RequestParam String subjectId, @RequestPart MultipartFile file) throws IOException {
        return uploads.upload(subjectId, file.getOriginalFilename(), file.getBytes());
    }

    @GetMapping("/documents")
    public List<DocumentRepository.DocumentRow> list(@RequestParam String subjectId) {
        return documents.documentsOf(subjectId);
    }

    @GetMapping("/search")
    public List<DocumentRepository.Hit> search(@RequestParam String subjectId, @RequestParam String q,
                                               @RequestParam(defaultValue = "5") int k) {
        if (q.isBlank() || k < 1 || k > 50) {
            throw new IllegalArgumentException("q must not be blank and k must be 1..50");
        }
        return documents.search(subjectId, embedder.embed(List.of(q)).getFirst(), k);
    }
}
