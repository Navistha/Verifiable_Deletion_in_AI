package org.verifiabledeletion.refapp.lineage;

/** The user asked to be deleted; we must not store anything new for them. */
public class SubjectBeingDeletedException extends RuntimeException {

    public SubjectBeingDeletedException(String subjectId) {
        super("A deletion is in progress for subject " + subjectId + "; uploads are refused until it finishes");
    }
}
