package org.verifiabledeletion.refapp.embed;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * An offline stand-in for a real embedding model ("feature hashing").
 *
 * Each word is hashed to one of the 768 positions and adds +1 or -1 there; the vector is then
 * scaled to length 1. Texts that share words get similar vectors, so search still finds the
 * right chunk for word-overlap queries. It knows nothing about meaning ("car" and "automobile"
 * are unrelated to it), which is fine for tests and for laptops without Ollama.
 *
 * Deterministic: the same text always gives the same vector, which makes tests repeatable.
 */
public class HashingEmbedder implements Embedder {

    @Override
    public List<float[]> embed(List<String> texts) {
        List<float[]> out = new ArrayList<>(texts.size());
        for (String text : texts) {
            out.add(embedOne(text));
        }
        return out;
    }

    @Override
    public String modelName() {
        return "hashing-768";
    }

    static float[] embedOne(String text) {
        float[] v = new float[DIMENSIONS];
        for (String word : text.toLowerCase(Locale.ROOT).split("[^\\p{L}\\p{N}]+")) {
            if (word.isEmpty()) {
                continue;
            }
            byte[] h = sha256(word);
            int index = Math.floorMod(((h[0] & 0xff) << 8) | (h[1] & 0xff), DIMENSIONS);
            v[index] += (h[2] & 1) == 0 ? 1f : -1f;
        }
        double norm = 0;
        for (float x : v) {
            norm += x * x;
        }
        if (norm > 0) {
            float scale = (float) (1 / Math.sqrt(norm));
            for (int i = 0; i < v.length; i++) {
                v[i] *= scale;
            }
        }
        return v;
    }

    private static byte[] sha256(String s) {
        try {
            return MessageDigest.getInstance("SHA-256").digest(s.getBytes(StandardCharsets.UTF_8));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }
}
