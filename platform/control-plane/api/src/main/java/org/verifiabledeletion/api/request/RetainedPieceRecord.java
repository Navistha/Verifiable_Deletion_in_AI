package org.verifiabledeletion.api.request;

import java.time.Instant;
import java.util.UUID;

/** One row of retained_piece: a piece a request did not delete because a retention rule kept it. */
public record RetainedPieceRecord(UUID requestId, String kind, String store, String locator, String dataType,
                                  String decision, Instant eraseOn, String rule, UUID supersededBy) {

    public static final String ERASE_ON = "ERASE_ON";
    public static final String HOLD = "HOLD";

    /** Identifies the same piece across requests (node ids can change, these three cannot). */
    public String pieceKey() {
        return kind + "|" + store + "|" + locator;
    }
}
