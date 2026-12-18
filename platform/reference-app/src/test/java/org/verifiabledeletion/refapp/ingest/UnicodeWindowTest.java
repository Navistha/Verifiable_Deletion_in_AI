package org.verifiabledeletion.refapp.ingest;

import java.util.ArrayList;
import java.util.Random;
import org.junit.jupiter.api.Test;
import static org.assertj.core.api.Assertions.assertThat;

class UnicodeWindowTest {

    @Test
    void unicodeWindowsPreserveContentWithoutOverlap() {
        var rng = new Random(1903);
        for (int n = 0; n < 500; n++) {
            var text = new StringBuilder();
            for (int i = 0; i < n % 99; i++) text.appendCodePoint(new int[]{65, 127801, 119070, 2337, 20013}[rng.nextInt(5)]);
            int limit = 1 + rng.nextInt(20);
            var chunks = new Chunker(limit, 0).split(text.toString());
            assertThat(String.join("", chunks)).isEqualTo(text.toString());
            for (var chunk : chunks) assertThat(chunk.codePointCount(0, chunk.length())).isBetween(1, limit);
        }
    }

    @Test
    void slidingUnicodeWindowsAreExact() {
        var text = "x\ud83c\udf0f\u0905x\ud83c\udf4bz".repeat(8);
        int[] cps = text.codePoints().toArray();
        for (int size = 1; size <= 16; size++) {
            for (int overlap = 0; overlap < size; overlap++) {
                var chunks = new Chunker(size, overlap).split(text);
                var expected = new ArrayList<String>();
                for (int i = 0; i < cps.length; i += size - overlap) {
                    expected.add(new String(cps, i, Math.min(size, cps.length - i)));
                    if (i + size >= cps.length) break;
                }
                assertThat(chunks).isEqualTo(expected);
            }
        }
    }

    @Test
    void whitespaceHasNoChunks() {
        assertThat(new Chunker(3, 2).split("  \n\t \u2003")).isEmpty();
    }
}
