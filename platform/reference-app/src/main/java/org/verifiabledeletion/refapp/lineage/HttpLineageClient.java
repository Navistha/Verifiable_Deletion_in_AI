package org.verifiabledeletion.refapp.lineage;

import org.springframework.http.HttpStatusCode;
import org.springframework.http.MediaType;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;

/** Calls POST /api/v1/lineage/uploads on the control plane with our APP key. */
public class HttpLineageClient implements LineageClient {

    private final RestClient http;

    public HttpLineageClient(RestClient.Builder builder, String controlPlaneUrl, String appKey) {
        this.http = builder.baseUrl(controlPlaneUrl).defaultHeader("X-API-Key", appKey).build();
    }

    @Override
    public void record(LineageUpload upload) {
        try {
            http.post().uri("/api/v1/lineage/uploads")
                    .contentType(MediaType.APPLICATION_JSON)
                    .body(upload)
                    .retrieve()
                    .onStatus(HttpStatusCode.valueOf(409)::equals, (req, res) -> {
                        throw new SubjectBeingDeletedException(upload.subjectId());
                    })
                    .toBodilessEntity();
        } catch (SubjectBeingDeletedException e) {
            throw e;
        } catch (RestClientException e) {
            throw new LineageUnavailableException("control plane did not record the upload: " + e.getMessage(), e);
        }
    }
}
