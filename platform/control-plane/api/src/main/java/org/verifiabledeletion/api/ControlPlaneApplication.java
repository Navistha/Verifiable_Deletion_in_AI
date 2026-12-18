package org.verifiabledeletion.api;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.context.properties.ConfigurationPropertiesScan;
import org.springframework.context.annotation.Import;
import org.springframework.scheduling.annotation.EnableScheduling;
import org.verifiabledeletion.bus.BusConfiguration;

/**
 * Entry point. @SpringBootApplication scans this package and below for @Component,
 * @RestController, @Configuration and so on. The bus module lives in another package,
 * so we @Import its configuration explicitly.
 */
@SpringBootApplication
@EnableScheduling
@ConfigurationPropertiesScan
@Import(BusConfiguration.class)
public class ControlPlaneApplication {

    public static void main(String[] args) {
        SpringApplication.run(ControlPlaneApplication.class, args);
    }
}
