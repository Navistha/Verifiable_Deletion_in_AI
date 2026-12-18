package org.verifiabledeletion.lineage;

/**
 * One node reachable from a subject, with how many subjects own it.
 * ownerCount == 1 means only this subject owns it, so it must be deleted.
 * ownerCount  > 1 means it is shared and must be kept.
 */
public record LineageEntry(long nodeId, PieceKind kind, String store, String locator, String contentHash, int ownerCount) {

    public boolean exclusive() {
        return ownerCount <= 1;
    }
}
