package org.verifiabledeletion.lineage;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.util.HexFormat;

/**
 * Turns a subject id into a pseudonym: HMAC-SHA256(secret, subjectId), as hex.
 *
 * Same id + same secret gives the same pseudonym, so an auditor holding the secret can
 * confirm "this tombstone is user 42". Without the secret it reveals nothing.
 * Caveat for the report: whoever holds the secret can re-link tombstones to people.
 *
 * TODO(java1+java2): Mahi's audit log needs the same function; move it to common once both use it.
 */
public final class Pseudonymizer {

    private final SecretKeySpec key;

    public Pseudonymizer(String secret) {
        if (secret == null || secret.length() < 16) {
            throw new IllegalArgumentException("pseudonym secret must be at least 16 characters");
        }
        this.key = new SecretKeySpec(secret.getBytes(StandardCharsets.UTF_8), "HmacSHA256");
    }

    public String pseudonym(String subjectId) {
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(key);
            return HexFormat.of().formatHex(mac.doFinal(subjectId.getBytes(StandardCharsets.UTF_8)));
        } catch (GeneralSecurityException e) {
            throw new IllegalStateException("HmacSHA256 unavailable", e);
        }
    }
}
