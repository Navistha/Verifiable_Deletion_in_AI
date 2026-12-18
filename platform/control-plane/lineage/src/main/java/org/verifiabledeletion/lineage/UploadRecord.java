package org.verifiabledeletion.lineage;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;

import java.util.List;

/**
 * Everything one upload creates, reported by the app BEFORE it writes the pieces
 * ("write-ahead lineage", see the reference app's UploadService).
 *
 * @param subjectId the user who uploaded
 * @param document  the original document as stored
 * @param derived   chunks, embeddings, cache entries made from it
 */
@JsonIgnoreProperties({"schemaVersion"}) // checked by the JSON Schema (contract 11) before we get here
public record UploadRecord(String subjectId, Piece document, List<Piece> derived) {

    public UploadRecord {
        derived = List.copyOf(derived);
    }
}
