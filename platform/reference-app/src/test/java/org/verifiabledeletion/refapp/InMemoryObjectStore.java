package org.verifiabledeletion.refapp;

import org.verifiabledeletion.refapp.store.ObjectStore;

import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

/** Test stand-in for MinIO: files in a map. */
class InMemoryObjectStore implements ObjectStore {

    private final Map<String, byte[]> files = new ConcurrentHashMap<>();
    volatile boolean down;

    @Override
    public String bucket() {
        return "ref-uploads";
    }

    @Override
    public void put(String key, byte[] content, String contentType) {
        if (down) {
            throw new IllegalStateException("object store is down (test)");
        }
        files.put(key, content.clone());
    }

    @Override
    public boolean exists(String key) {
        return files.containsKey(key);
    }

    @Override
    public byte[] get(String key) {
        return files.get(key);
    }
}
