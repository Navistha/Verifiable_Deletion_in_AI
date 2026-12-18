package org.verifiabledeletion.refapp.lineage;

import org.junit.jupiter.api.Test;
import org.springframework.http.HttpMethod;
import org.springframework.http.HttpStatus;
import org.springframework.test.web.client.MockRestServiceServer;
import org.springframework.web.client.RestClient;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.header;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.jsonPath;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.method;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.requestTo;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withServerError;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withStatus;

/** The HTTP call to the control plane, against a fake server (no network). */
class HttpLineageClientTest {

    private static final LineageUpload UPLOAD = new LineageUpload("u1",
            new LineageUpload.Piece("DOCUMENT", "minio", "ref-uploads/documents/d1", "abc", null),
            List.of(new LineageUpload.Piece("CHUNK", "postgres", "refapp.ref_chunk/c1", "def", null)));

    @Test
    void sendsTheUploadWithTheAppKey() {
        RestClient.Builder builder = RestClient.builder();
        MockRestServiceServer server = MockRestServiceServer.bindTo(builder).build();
        server.expect(requestTo("http://cp/api/v1/lineage/uploads"))
                .andExpect(method(HttpMethod.POST))
                .andExpect(header("X-API-Key", "the-app-key"))
                .andExpect(jsonPath("$.subjectId").value("u1"))
                .andExpect(jsonPath("$.derived[0].locator").value("refapp.ref_chunk/c1"))
                .andRespond(withStatus(HttpStatus.CREATED));

        new HttpLineageClient(builder, "http://cp", "the-app-key").record(UPLOAD);
        server.verify();
    }

    @Test
    void conflictMeansTheUserIsBeingDeleted() {
        RestClient.Builder builder = RestClient.builder();
        MockRestServiceServer server = MockRestServiceServer.bindTo(builder).build();
        server.expect(requestTo("http://cp/api/v1/lineage/uploads")).andRespond(withStatus(HttpStatus.CONFLICT));

        assertThatThrownBy(() -> new HttpLineageClient(builder, "http://cp", "k").record(UPLOAD))
                .isInstanceOf(SubjectBeingDeletedException.class);
    }

    @Test
    void anyOtherFailureMeansUnavailable() {
        RestClient.Builder builder = RestClient.builder();
        MockRestServiceServer server = MockRestServiceServer.bindTo(builder).build();
        server.expect(requestTo("http://cp/api/v1/lineage/uploads")).andRespond(withServerError());

        assertThatThrownBy(() -> new HttpLineageClient(builder, "http://cp", "k").record(UPLOAD))
                .isInstanceOf(LineageUnavailableException.class);
    }
}
