package org.verifiabledeletion.refapp.ingest;

import java.util.ArrayList;
import java.util.List;

/**
 * Cuts a text into overlapping pieces of at most {@code size} characters.
 *
 * Why overlap: if a sentence is cut in two at a chunk border, the overlap means at least one
 * chunk still holds it whole, so search can still find it.
 *
 * Cuts are moved back to the last whitespace when there is one, so words are not split.
 */
public class Chunker {

    private final int size;
    private final int overlap;

    public Chunker(int size, int overlap) {
        if (size <= 0 || overlap < 0 || overlap >= size) {
            throw new IllegalArgumentException("need size > 0 and 0 <= overlap < size");
        }
        this.size = size;
        this.overlap = overlap;
    }

    public List<String> split(String text) {
        List<String> chunks = new ArrayList<>();
        String t = text.strip();
        int start = 0;
        while (start < t.length()) {
            // Count Unicode code points so neither boundary splits a surrogate pair.
            int end = start;
            for (int i = 0; i < size && end < t.length(); i++) {
                end += Character.charCount(t.codePointAt(end));
            }
            if (end < t.length()) {
                int space = t.lastIndexOf(' ', end);
                if (space > start && t.codePointCount(start, space) > overlap) {
                    end = space; // cut at a word boundary, but only if that still moves us forward
                }
            }
            String chunk = t.substring(start, end).strip();
            if (!chunk.isEmpty()) {
                chunks.add(chunk);
            }
            if (end == t.length()) {
                break;
            }
            start = t.offsetByCodePoints(end, -overlap);
        }
        return chunks;
    }
}
