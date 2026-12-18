package org.verifiabledeletion.refapp.lineage;

import java.util.List;

/**
 * The JSON body of POST /api/v1/lineage/uploads on the control plane.
 * Kept as our own copy (not imported from the control plane) because an outside app only
 * knows the HTTP API. The JSON Schema is contract 11 (contracts/schemas/11-lineage-upload.schema.json).
 */
public record LineageUpload(String schemaVersion, String subjectId, Piece document, List<Piece> derived) {

    public LineageUpload(String subjectId, Piece document, List<Piece> derived) {
        this("0.1", subjectId, document, derived);
    }

    /**
     * @param kind        DOCUMENT, CHUNK, EMBEDDING, CACHE_ENTRY, OBJECT, ROW
     * @param store       which store holds it; must match a store name in the control plane's vd.bus.stores
     * @param locator     where exactly, in a format the store's handler understands (see LOCATORS.md)
     * @param contentHash SHA-256 of the content, so a scan can look for copies elsewhere
     * @param derivedFrom locator of the parent piece; null means "derived from the document"
     */
    public record Piece(String kind, String store, String locator, String contentHash, String derivedFrom) {
    }
}
