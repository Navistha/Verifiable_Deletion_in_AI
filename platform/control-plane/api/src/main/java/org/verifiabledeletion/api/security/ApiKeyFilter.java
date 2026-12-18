package org.verifiabledeletion.api.security;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.EnumSet;
import java.util.List;
import java.util.Set;

/**
 * Checks the X-API-Key header on every /api/** call before any controller runs.
 *
 *   no key or unknown key        401 Unauthorized
 *   known key, wrong role        403 Forbidden
 *
 * Who may do what (anything not listed here is ADMIN only: "deny by default"):
 *
 *   POST /api/v1/deletion-requests/{id}/retry|close    ADMIN
 *   POST /api/v1/deletion-requests, GET .../{id}        CLIENT, ADMIN
 *   POST /api/v1/lineage/uploads                        APP, ADMIN
 *   GET  /api/v1/lineage/subjects/{id}/plan             APP, ADMIN
 *
 * Only /actuator/health and /actuator/info stay open, so
 * Docker and CI can check the app is alive without a key.
 *
 * Why not Spring Security? It can do this, but it brings a lot of machinery (sessions, CSRF,
 * filter chains) that a machine-to-machine API with three fixed keys does not need. This one
 * class is the whole rule and can be read top to bottom. If we ever need users and logins,
 * Spring Security is the right move.
 */
@Component
public class ApiKeyFilter extends OncePerRequestFilter {

    public static final String HEADER = "X-API-Key";

    private record KnownKey(Role role, byte[] hash) {
    }

    private final List<KnownKey> keys = new ArrayList<>();

    public ApiKeyFilter(SecurityProperties props) {
        props.clientKeys().forEach(k -> keys.add(new KnownKey(Role.CLIENT, sha256(k))));
        props.appKeys().forEach(k -> keys.add(new KnownKey(Role.APP, sha256(k))));
        props.adminKeys().forEach(k -> keys.add(new KnownKey(Role.ADMIN, sha256(k))));
    }

    @Override
    protected boolean shouldNotFilter(HttpServletRequest request) {
        return path(request).equals("/actuator/health") || path(request).equals("/actuator/info");
    }

    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response, FilterChain chain)
            throws ServletException, IOException {
        Role caller = roleFor(request.getHeader(HEADER));
        if (caller == null) {
            reject(response, HttpStatus.UNAUTHORIZED, "Missing or unknown " + HEADER + " header");
            return;
        }
        Set<Role> allowed = allowedRoles(request.getMethod(), path(request));
        if (!allowed.contains(caller)) {
            reject(response, HttpStatus.FORBIDDEN, "Role " + caller + " may not call this endpoint");
            return;
        }
        chain.doFilter(request, response);
    }

    /** The routing table above, as code. Order matters: most specific first. */
    static Set<Role> allowedRoles(String method, String path) {
        boolean post = "POST".equals(method);
        boolean get = "GET".equals(method);
        if (path.matches("/api/v1/deletion-requests/[^/]+/(retry|close)")) {
            return EnumSet.of(Role.ADMIN);
        }
        if ((post && path.equals("/api/v1/deletion-requests")) || (get && path.matches("/api/v1/deletion-requests/[^/]+"))) {
            return EnumSet.of(Role.CLIENT, Role.ADMIN);
        }
        if ((post && path.equals("/api/v1/lineage/uploads")) || (get && path.matches("/api/v1/lineage/subjects/[^/]+/plan"))) {
            return EnumSet.of(Role.APP, Role.ADMIN);
        }
        return EnumSet.of(Role.ADMIN);
    }

    /**
     * Compares the given key with every configured key in constant time: MessageDigest.isEqual
     * does not stop at the first different byte, and we never stop at the first match. So the
     * response time does not leak how much of a key was right.
     */
    private Role roleFor(String given) {
        if (given == null || given.isEmpty()) {
            return null;
        }
        byte[] givenHash = sha256(given);
        Role match = null;
        for (KnownKey key : keys) {
            if (MessageDigest.isEqual(givenHash, key.hash()) && match == null) {
                match = key.role();
            }
        }
        return match;
    }

    private static String path(HttpServletRequest request) {
        return request.getRequestURI().substring(request.getContextPath().length());
    }

    private static void reject(HttpServletResponse response, HttpStatus status, String detail) throws IOException {
        response.setStatus(status.value());
        response.setContentType(MediaType.APPLICATION_PROBLEM_JSON_VALUE);
        response.getWriter().write("{\"status\":" + status.value() + ",\"title\":\"" + status.getReasonPhrase()
                + "\",\"detail\":\"" + detail + "\"}");
    }

    private static byte[] sha256(String s) {
        try {
            return MessageDigest.getInstance("SHA-256").digest(s.getBytes(StandardCharsets.UTF_8));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException("SHA-256 is always available in Java", e);
        }
    }
}
