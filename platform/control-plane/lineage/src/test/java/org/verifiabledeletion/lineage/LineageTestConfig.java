package org.verifiabledeletion.lineage;

import org.springframework.boot.SpringBootConfiguration;
import org.springframework.boot.testcontainers.service.connection.ServiceConnection;
import org.springframework.context.annotation.Bean;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.testcontainers.postgresql.PostgreSQLContainer;

/**
 * Test-only wiring. The lineage module is a library (no main class), so tests need a tiny
 * configuration of their own. @ServiceConnection tells Spring Boot to point the DataSource
 * at the throwaway PostgreSQL container that Testcontainers starts in Docker.
 */
@SpringBootConfiguration
class LineageTestConfig {

    @Bean
    @ServiceConnection
    PostgreSQLContainer postgres() {
        return new PostgreSQLContainer("pgvector/pgvector:pg16");
    }

    @Bean
    LineageService lineageService(JdbcClient jdbc) {
        return new LineageService(jdbc, new Pseudonymizer("test-secret-at-least-16-chars"));
    }
}
