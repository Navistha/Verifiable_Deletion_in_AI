package org.verifiabledeletion.api;

import org.junit.jupiter.api.Test;
import org.verifiabledeletion.bus.BusProperties;

import java.time.Duration;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

class BusPropertiesTest {
    private final BusProperties bus = new BusProperties(List.of("redis"), 5, Duration.ofSeconds(30), 50, Duration.ofDays(7));

    @Test
    void firstRetryIsAttemptTwo() {
        assertThat(bus.backoffBefore(2)).isEqualTo(Duration.ofSeconds(30));
        assertThat(bus.backoffBefore(3)).isEqualTo(Duration.ofMinutes(1));
        assertThat(bus.backoffBefore(4)).isEqualTo(Duration.ofMinutes(2));
    }

    @Test
    void exponentialDelayHasABound() {
        assertThat(bus.backoffBefore(12)).isEqualTo(Duration.ofSeconds(30 * 1024));
        assertThat(bus.backoffBefore(80)).isEqualTo(bus.backoffBefore(12));
    }
}
