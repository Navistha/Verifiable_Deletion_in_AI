package org.verifiabledeletion.refapp.ingest;

import org.junit.jupiter.api.Test;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class ChunkerTest {

    @Test
    void shortTextIsOneChunk() {
        assertThat(new Chunker(100, 10).split("  hello world  ")).containsExactly("hello world");
    }

    @Test
    void longTextIsCutAtSpacesWithOverlapAndNothingIsLost() {
        String text = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu";
        List<String> chunks = new Chunker(20, 6).split(text);

        assertThat(chunks).hasSizeGreaterThan(1);
        chunks.forEach(c -> assertThat(c.length()).isLessThanOrEqualTo(20));
        // every word appears in some chunk, whole
        for (String word : text.split(" ")) {
            assertThat(chunks).anySatisfy(c -> assertThat(c.split(" ")).contains(word));
        }
        // neighbours share some text (the overlap)
        for (int i = 1; i < chunks.size(); i++) {
            String previousTail = chunks.get(i - 1).substring(Math.max(0, chunks.get(i - 1).length() - 6)).strip();
            assertThat(chunks.get(i)).containsAnyOf(previousTail.split(" "));
        }
    }

    @Test
    void textWithoutSpacesStillAdvances() {
        List<String> chunks = new Chunker(10, 3).split("x".repeat(35));
        assertThat(chunks).allSatisfy(c -> assertThat(c.length()).isLessThanOrEqualTo(10));
        assertThat(String.join("", chunks).length()).isGreaterThanOrEqualTo(35);
    }

    @Test
    void overlapMustBeSmallerThanSize() {
        assertThatThrownBy(() -> new Chunker(10, 10)).isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void bothBoundariesRespectSupplementaryCharacters() {
        assertThat(new Chunker(2, 1).split("a🚀b🌍")).containsExactly("a🚀", "🚀b", "b🌍");
        assertThat(new Chunker(1, 0).split("🚀🌍")).containsExactly("🚀", "🌍");
    }
}
