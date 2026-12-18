package org.verifiabledeletion.refapp.store;

import org.springframework.data.redis.core.StringRedisTemplate;

import java.time.Duration;

/**
 * A Redis cache of document previews (the first few hundred characters), as many apps keep
 * to show a list quickly. It is a copy of user data in a third place, with its own lifetime
 * (TTL), and it carries no user id in its value: a classic thing deletion forgets.
 */
public class CacheStore {

    private final StringRedisTemplate redis;
    private final Duration ttl;

    public CacheStore(StringRedisTemplate redis, Duration ttl) {
        this.redis = redis;
        this.ttl = ttl;
    }

    public static String previewKey(String documentId) {
        return "ref:preview:" + documentId;
    }

    public void putPreview(String documentId, String preview) {
        redis.opsForValue().set(previewKey(documentId), preview, ttl);
    }

    public String preview(String documentId) {
        return redis.opsForValue().get(previewKey(documentId));
    }
}
