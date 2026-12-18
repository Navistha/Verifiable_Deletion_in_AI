package org.verifiabledeletion.api.security;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.verifiabledeletion.api.config.DeletionProperties;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * Refuses to start the app with the made-up secrets from application.yml, unless
 * vd.allow-dev-defaults=true (set by the "local" profile and by the tests).
 *
 * Why: the defaults are in a public repo. If someone deploys without setting the real
 * values, anyone could call the admin API, and every tombstone pseudonym could be reversed
 * by hashing guessed subject ids with the known secret. Failing loudly at startup is
 * better than running quietly insecure.
 */
@Component
public class DevDefaultsGuard {

    static final String DEV_PREFIX = "dev-only";

    public DevDefaultsGuard(SecurityProperties security, DeletionProperties deletion,
                            @Value("${vd.allow-dev-defaults:false}") boolean allowDevDefaults) {
        List<String> problems = problems(security, deletion);
        if (!problems.isEmpty() && !allowDevDefaults) {
            throw new IllegalStateException("Unsafe settings: " + String.join("; ", problems)
                    + ". Set real values in your .env, or run with the 'local' profile for development.");
        }
    }

    static List<String> problems(SecurityProperties security, DeletionProperties deletion) {
        List<String> problems = new ArrayList<>();
        check(problems, "VD_PSEUDONYM_SECRET", deletion.pseudonymSecret());
        checkAll(problems, "VD_CLIENT_KEY", security.clientKeys());
        checkAll(problems, "VD_APP_KEY", security.appKeys());
        checkAll(problems, "VD_ADMIN_KEY", security.adminKeys());
        Set<String> seen = new HashSet<>();
        for (List<String> keys : List.of(security.clientKeys(), security.appKeys(), security.adminKeys())) {
            for (String key : keys) {
                if (!seen.add(key)) {
                    problems.add("the same API key is listed twice (keys must be unique across roles)");
                }
            }
        }
        return problems;
    }

    private static void checkAll(List<String> problems, String name, List<String> keys) {
        if (keys.isEmpty()) {
            problems.add(name + " is empty");
        }
        for (String key : keys) {
            check(problems, name, key);
        }
    }

    private static void check(List<String> problems, String name, String value) {
        if (value == null || value.isBlank()) {
            problems.add(name + " is empty");
        } else if (value.startsWith(DEV_PREFIX)) {
            problems.add(name + " is still the public dev default");
        } else if (value.length() < 32) {
            problems.add(name + " has a key shorter than 32 characters");
        }
    }
}
