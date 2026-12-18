package org.verifiabledeletion.lineage;

import java.util.List;
import java.util.Map;

/**
 * What a deletion of one subject will do, worked out BEFORE anything is deleted.
 *
 * @param toDelete   per store, the pieces only this subject owns
 * @param keptShared pieces other subjects also own, so they stay
 */
public record DeletionPlan(String subjectId, Map<String, List<LineageEntry>> toDelete, List<LineageEntry> keptShared) {

    public DeletionPlan {
        toDelete = Map.copyOf(toDelete);
        keptShared = List.copyOf(keptShared);
    }

    /** True when this subject owns nothing exclusively. Not called isEmpty, so Jackson does not add it to the JSON. */
    public boolean nothingToDelete() {
        return toDelete.isEmpty();
    }
}
