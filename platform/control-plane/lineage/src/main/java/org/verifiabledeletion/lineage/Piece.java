package org.verifiabledeletion.lineage;

import java.util.Objects;

/**
 * One stored thing: "an EMBEDDING in store pgvector at locator embeddings:7-0".
 *
 * @param derivedFrom locator of the piece this one was made from, in the same upload.
 *                    null means it was made directly from the uploaded document.
 */
public record Piece(PieceKind kind, String store, String locator, String contentHash, String derivedFrom) {

    public Piece {
        Objects.requireNonNull(kind, "kind");
        Objects.requireNonNull(store, "store");
        Objects.requireNonNull(locator, "locator");
        if (kind == PieceKind.SUBJECT) {
            throw new IllegalArgumentException("SUBJECT is not a stored piece");
        }
    }

    public static Piece of(PieceKind kind, String store, String locator, String contentHash) {
        return new Piece(kind, store, locator, contentHash, null);
    }

    public Piece derivedFrom(String parentLocator) {
        return new Piece(kind, store, locator, contentHash, parentLocator);
    }
}
