package org.verifiabledeletion.refapp.embed;

import java.util.List;

/**
 * Turns text into a vector of numbers so that similar texts get nearby vectors.
 * An interface so the app can use the real model (Ollama) or an offline stand-in (tests).
 */
public interface Embedder {

    /** Every vector has this many numbers; must match vector(768) in the SQL schema. */
    int DIMENSIONS = 768;

    /** One vector per input text, in the same order. */
    List<float[]> embed(List<String> texts);

    /** Stored next to each vector, so we always know which model made it. */
    String modelName();
}
