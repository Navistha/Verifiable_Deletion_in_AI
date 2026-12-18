package org.verifiabledeletion.adapters;

import org.verifiabledeletion.lineage.Piece;
import org.verifiabledeletion.lineage.UploadRecord;
import tools.jackson.databind.json.JsonMapper;

import java.util.List;

/** Writes an UploadRecord as contract 11 JSON (adds schemaVersion, names kinds as text). */
public final class LineageJson {

    private LineageJson() {
    }

    record PieceOut(String kind, String store, String locator, String contentHash, String derivedFrom) {
    }

    record UploadOut(String schemaVersion, String subjectId, PieceOut document, List<PieceOut> derived) {
    }

    private static PieceOut out(Piece p) {
        return new PieceOut(p.kind().name(), p.store(), p.locator(), p.contentHash(), p.derivedFrom());
    }

    public static String toJson(JsonMapper json, UploadRecord upload) {
        return json.writeValueAsString(new UploadOut("0.1", upload.subjectId(), out(upload.document()),
                upload.derived().stream().map(LineageJson::out).toList()));
    }
}
