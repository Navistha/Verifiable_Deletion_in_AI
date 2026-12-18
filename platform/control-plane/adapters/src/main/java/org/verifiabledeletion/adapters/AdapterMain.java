package org.verifiabledeletion.adapters;

import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.verifiabledeletion.contracts.Contract;
import org.verifiabledeletion.contracts.ContractValidator;
import org.verifiabledeletion.lineage.UploadRecord;
import tools.jackson.databind.json.JsonMapper;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.util.List;

/**
 * Command line:
 *   adapters <openwebui|dify|ragflow> <jdbc-url> <db-user> <db-password> <subject-id> [post <control-plane-url> <app-key>]
 *
 * Without "post" it prints one contract 11 JSON per line (a dry run you can read first).
 * With "post" it also sends each one to POST /api/v1/lineage/uploads. Every upload is checked
 * against contract 11 before it is printed or sent.
 */
public final class AdapterMain {

    private AdapterMain() {
    }

    public static void main(String[] args) throws Exception {
        if (args.length != 5 && args.length != 8) {
            System.err.println("usage: <openwebui|dify|ragflow> <jdbc-url> <db-user> <db-password> <subject-id> [post <url> <app-key>]");
            System.exit(2);
        }
        JsonMapper json = JsonMapper.builder().build();
        JdbcClient jdbc = JdbcClient.create(new DriverManagerDataSource(args[1], args[2], args[3]));
        AppAdapter adapter = switch (args[0]) {
            case "openwebui" -> new OpenWebUiAdapter(jdbc);
            case "dify" -> new DifyAdapter(jdbc, json);
            case "ragflow" -> new RagflowAdapter(jdbc);
            default -> throw new IllegalArgumentException("unknown app " + args[0]);
        };
        System.err.println("# " + adapter.app() + " adapter, queries written for " + adapter.assumedVersion()
                + " (check against the deployed version)");
        adapter.knownGaps().forEach(g -> System.err.println("# not covered: " + g));

        ContractValidator validator = new ContractValidator();
        List<UploadRecord> uploads = adapter.rebuild(args[4]);
        HttpClient http = HttpClient.newHttpClient();
        for (UploadRecord upload : uploads) {
            String body = LineageJson.toJson(json, upload);
            validator.requireValid(Contract.LINEAGE_UPLOAD, body);
            System.out.println(body);
            if (args.length == 8 && "post".equals(args[5])) {
                HttpResponse<String> res = http.send(HttpRequest.newBuilder(URI.create(args[6] + "/api/v1/lineage/uploads"))
                        .header("Content-Type", "application/json").header("X-API-Key", args[7])
                        .POST(HttpRequest.BodyPublishers.ofString(body)).build(), HttpResponse.BodyHandlers.ofString());
                if (res.statusCode() != 201) {
                    System.err.println("# control plane answered " + res.statusCode() + ": " + res.body());
                }
            }
        }
        System.err.println("# " + uploads.size() + " document(s) for subject " + args[4]);
    }
}
