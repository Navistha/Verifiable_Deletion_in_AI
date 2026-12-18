package org.verifiabledeletion.api.security;

/** Who is calling. Each API key maps to exactly one role. */
public enum Role {
    CLIENT,
    APP,
    ADMIN
}
