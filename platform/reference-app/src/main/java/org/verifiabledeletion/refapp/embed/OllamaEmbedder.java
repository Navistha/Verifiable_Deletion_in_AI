package org.verifiabledeletion.refapp.embed;

import org.springframework.http.MediaType;
import org.springframework.web.client.RestClient;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * The real embedding model, served by Ollama (infra/base.yml starts it).
 *
 *   POST {ollama}/api/embed   {"model": "nomic-embed-text", "input": ["text 1", "text 2"]}
 *   ->                         {"embeddings": [[0.01, ...], [0.02, ...]]}
 *
 * The model must be pulled once before first use (see application.yml).
 */
public class OllamaEmbedder implements Embedder {

    private final RestClient http;
    private final String model;

    public OllamaEmbedder(RestClient.Builder builder, String baseUrl, String model) {
        this.http = builder.baseUrl(baseUrl).build();
        this.model = model;
    }

    record EmbedResponse(List<List<Float>> embeddings) {
    }

    @Override
    public List<float[]> embed(List<String> texts) {
        if (texts.isEmpty()) {
            return List.of();
        }
        EmbedResponse response = http.post().uri("/api/embed")
                .contentType(MediaType.APPLICATION_JSON)
                .body(Map.of("model", model, "input", texts))
                .retrieve()
                .body(EmbedResponse.class);
        if (response == null || response.embeddings() == null || response.embeddings().size() != texts.size()) {
            throw new IllegalStateException("Ollama returned no or the wrong number of embeddings");
        }
        List<float[]> out = new ArrayList<>(texts.size());
        for (List<Float> e : response.embeddings()) {
            if (e.size() != DIMENSIONS) {
                throw new IllegalStateException("Model " + model + " makes vectors of " + e.size()
                        + " numbers, but the database column holds " + DIMENSIONS + ". Use a 768-dimension model.");
            }
            float[] v = new float[e.size()];
            for (int i = 0; i < v.length; i++) {
                v[i] = e.get(i);
            }
            out.add(v);
        }
        return out;
    }

    @Override
    public String modelName() {
        return model;
    }
}
