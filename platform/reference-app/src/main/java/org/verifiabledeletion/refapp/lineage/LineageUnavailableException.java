package org.verifiabledeletion.refapp.lineage;

/** The lineage graph could not record the upload, so the upload must not happen. */
public class LineageUnavailableException extends RuntimeException {

    public LineageUnavailableException(String message, Throwable cause) {
        super(message, cause);
    }
}
