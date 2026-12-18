package org.verifiabledeletion.refapp.ingest;

/**
 * A store (MinIO, PostgreSQL, Redis) failed while writing an upload, AFTER its lineage was
 * recorded. Nothing is lost track of: the lineage lists every piece we meant to write. The
 * caller may simply retry the upload (it gets new ids; the half-written pieces stay findable).
 */
public class StorageUnavailableException extends RuntimeException {

    public StorageUnavailableException(String message, Throwable cause) {
        super(message, cause);
    }
}
