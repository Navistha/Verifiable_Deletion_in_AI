package org.verifiabledeletion.refapp;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.context.properties.ConfigurationPropertiesScan;

/** The reference RAG app. See pom.xml for what it is and why it exists. */
@SpringBootApplication
@ConfigurationPropertiesScan
public class RefAppApplication {

    public static void main(String[] args) {
        SpringApplication.run(RefAppApplication.class, args);
    }
}
