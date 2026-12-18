package org.verifiabledeletion.api.security;

import org.junit.jupiter.api.Test;
import org.verifiabledeletion.api.config.DeletionProperties;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.verifiabledeletion.api.security.Role.ADMIN;
import static org.verifiabledeletion.api.security.Role.APP;
import static org.verifiabledeletion.api.security.Role.CLIENT;

/** Plain unit tests (no Spring, no Docker) for the access table and the startup guard. */
class SecurityRulesTest {

    @Test
    void accessTableMatchesTheDocumentation() {
        assertThat(ApiKeyFilter.allowedRoles("POST", "/api/v1/deletion-requests")).containsOnly(CLIENT, ADMIN);
        assertThat(ApiKeyFilter.allowedRoles("GET", "/api/v1/deletion-requests/abc")).containsOnly(CLIENT, ADMIN);
        assertThat(ApiKeyFilter.allowedRoles("POST", "/api/v1/deletion-requests/abc/retry")).containsOnly(ADMIN);
        assertThat(ApiKeyFilter.allowedRoles("POST", "/api/v1/deletion-requests/abc/close")).containsOnly(ADMIN);
        assertThat(ApiKeyFilter.allowedRoles("POST", "/api/v1/lineage/uploads")).containsOnly(APP, ADMIN);
        assertThat(ApiKeyFilter.allowedRoles("GET", "/api/v1/lineage/subjects/u1/plan")).containsOnly(APP, ADMIN);
        // Deny by default: anything new is admin-only until someone decides otherwise.
        assertThat(ApiKeyFilter.allowedRoles("DELETE", "/api/v1/deletion-requests/abc")).containsOnly(ADMIN);
        assertThat(ApiKeyFilter.allowedRoles("GET", "/api/v1/something-new")).containsOnly(ADMIN);
    }

    private static SecurityProperties props(String client, String app, String admin) {
        return new SecurityProperties(List.of(client), List.of(app), List.of(admin));
    }

    @Test
    void guardRefusesDevDefaultsShortKeysAndSharedKeys() {
        DeletionProperties devSecret = new DeletionProperties(null, "dev-only-secret-change-me", null, null, null, null);
        SecurityProperties devKeys = props("dev-only-client-key", "dev-only-app-key", "dev-only-admin-key");
        assertThat(DevDefaultsGuard.problems(devKeys, devSecret)).hasSize(4);
        assertThatThrownBy(() -> new DevDefaultsGuard(devKeys, devSecret, false))
                .isInstanceOf(IllegalStateException.class).hasMessageContaining("VD_ADMIN_KEY");

        String a = "a".repeat(32);
        String b = "b".repeat(32);
        DeletionProperties realSecret = new DeletionProperties(null, "s".repeat(40), null, null, null, null);
        assertThat(DevDefaultsGuard.problems(props(a, b, a), realSecret))
                .containsExactly("the same API key is listed twice (keys must be unique across roles)");
        assertThat(DevDefaultsGuard.problems(props(a, b, "short"), realSecret))
                .containsExactly("VD_ADMIN_KEY has a key shorter than 32 characters");
        // Rotation: two app keys at once is fine, as long as both are strong.
        assertThat(DevDefaultsGuard.problems(new SecurityProperties(List.of(a), List.of(b, "d".repeat(40)), List.of("c".repeat(32))),
                realSecret)).isEmpty();
        assertThat(DevDefaultsGuard.problems(new SecurityProperties(List.of(a), List.of(), List.of("c".repeat(32))), realSecret))
                .containsExactly("VD_APP_KEY is empty");
        assertThat(DevDefaultsGuard.problems(props(a, b, "c".repeat(32)), realSecret)).isEmpty();
        org.junit.jupiter.api.Assertions.assertDoesNotThrow(() -> new DevDefaultsGuard(devKeys, devSecret, true));
    }

    @Test
    void onlyExplicitHealthAndInfoPathsBypassTheFilter() {
        var filter = new ApiKeyFilter(props("client", "app", "admin"));
        var request = new org.springframework.mock.web.MockHttpServletRequest();
        for (String path : List.of("/actuator/health", "/actuator/info")) {
            request.setRequestURI(path);
            assertThat(filter.shouldNotFilter(request)).isTrue();
        }
        for (String path : List.of("/api/v1/deletion-requests", "/new-route", "/actuator/env")) {
            request.setRequestURI(path);
            assertThat(filter.shouldNotFilter(request)).isFalse();
        }
    }
}
