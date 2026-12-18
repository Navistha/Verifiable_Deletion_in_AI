package org.verifiabledeletion.refapp.store;

/**
 * Where uploaded files are kept. An interface so tests can run without MinIO
 * (see MinioObjectStore for the real one).
 */
public interface ObjectStore {

    String bucket();

    void put(String key, byte[] content, String contentType);

    boolean exists(String key);

    byte[] get(String key);
}
