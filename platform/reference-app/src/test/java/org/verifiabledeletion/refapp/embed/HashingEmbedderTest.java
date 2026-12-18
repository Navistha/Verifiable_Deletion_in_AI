package org.verifiabledeletion.refapp.embed;

import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.within;

class HashingEmbedderTest {

    private static double cosine(float[] a, float[] b) {
        double dot = 0;
        for (int i = 0; i < a.length; i++) {
            dot += a[i] * b[i];
        }
        return dot; // both have length 1
    }

    @Test
    void vectorsHaveTheRightSizeLengthOneAndAreRepeatable() {
        float[] v = HashingEmbedder.embedOne("The quick brown fox");
        assertThat(v).hasSize(Embedder.DIMENSIONS);
        assertThat(cosine(v, v)).isCloseTo(1.0, within(1e-5));
        assertThat(HashingEmbedder.embedOne("the QUICK brown fox!")).containsExactly(v);
    }

    @Test
    void sharedWordsMeanCloserVectors() {
        float[] query = HashingEmbedder.embedOne("rabbitmq dead letter queue");
        float[] related = HashingEmbedder.embedOne("messages go to the dead letter queue in rabbitmq");
        float[] unrelated = HashingEmbedder.embedOne("pasta recipe with tomatoes and basil");
        assertThat(cosine(query, related)).isGreaterThan(cosine(query, unrelated));
    }
}
