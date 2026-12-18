package org.verifiabledeletion.api.security;

import org.springframework.boot.context.properties.ConfigurationProperties;

import java.util.List;

/**
 * Settings under "vd.security": the API keys of each kind of caller. Real values come from
 * environment variables (VD_CLIENT_KEY, VD_APP_KEY, VD_ADMIN_KEY); see application.yml.
 *
 * Each may hold SEVERAL keys separated by commas ("keyA,keyB"). That allows
 *   - one key per app (Open WebUI adapter, reference app, ...), so one leak can be revoked alone;
 *   - rotation without downtime: add the new key, move callers over, then remove the old one.
 *
 * @param clientKeys whoever files deletion requests and reads their status (a user portal, a DPO tool)
 * @param appKeys    an AI app reporting what an upload created (the reference app, the adapters)
 * @param adminKeys  the operator: everything, including retry and close
 */
@ConfigurationProperties("vd.security")
public record SecurityProperties(List<String> clientKeys, List<String> appKeys, List<String> adminKeys) {

    public SecurityProperties {
        clientKeys = clean(clientKeys);
        appKeys = clean(appKeys);
        adminKeys = clean(adminKeys);
    }

    private static List<String> clean(List<String> keys) {
        return keys == null ? List.of() : keys.stream().map(String::strip).filter(k -> !k.isEmpty()).toList();
    }
}
