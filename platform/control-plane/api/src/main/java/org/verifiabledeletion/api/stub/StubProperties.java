package org.verifiabledeletion.api.stub;

import org.springframework.boot.context.properties.ConfigurationProperties;

import java.util.List;

/** Settings under "vd.stub": how the pretend handlers misbehave, for testing failure paths. */
@ConfigurationProperties("vd.stub")
public record StubProperties(List<String> failingStores, List<String> silentStores,
                             List<String> failingModels, List<String> leakyModels) {

    public StubProperties {
        failingStores = copy(failingStores);
        silentStores = copy(silentStores);
        failingModels = copy(failingModels);
        leakyModels = copy(leakyModels);
    }

    private static List<String> copy(List<String> list) {
        return list == null ? List.of() : List.copyOf(list);
    }
}
