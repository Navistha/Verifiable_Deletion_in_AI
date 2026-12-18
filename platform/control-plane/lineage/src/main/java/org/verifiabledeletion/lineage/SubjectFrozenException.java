package org.verifiabledeletion.lineage;

/** Thrown when an app tries to record an upload for a subject whose deletion is in progress. */
public class SubjectFrozenException extends RuntimeException {

    public SubjectFrozenException(String subjectId) {
        super("Subject " + subjectId + " is being deleted; new uploads are refused");
    }
}
