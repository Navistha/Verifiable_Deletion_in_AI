package org.verifiabledeletion.adapters;

import java.util.regex.Pattern;

/** Contract 11 only accepts SHA-256 (64 lowercase hex). Apps store other hashes too; drop those. */
final class Hashes {

    private static final Pattern SHA256 = Pattern.compile("^[0-9a-f]{64}$");

    private Hashes() {
    }

    static String sha256OrNull(String value) {
        if (value == null) {
            return null;
        }
        String v = value.strip().toLowerCase(java.util.Locale.ROOT);
        return SHA256.matcher(v).matches() ? v : null;
    }
}
