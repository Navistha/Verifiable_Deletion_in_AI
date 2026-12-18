package org.verifiabledeletion.refapp.ingest;

import java.util.UUID;

/**
 * How this app writes a piece's location in the lineage graph. The store handlers (java2)
 * read these to know exactly what to delete, so the format is an agreement between us:
 *
 *   minio        <bucket>/<object key>             ref-uploads/documents/6f1c...
 *   postgres     <schema>.<table>/<id>             refapp.ref_chunk/0b6f...
 *   pgvector     <schema>.<table>/<id>             refapp.ref_embedding/9a3e...
 *   redis        <key>                             ref:preview:6f1c...
 *
 * For tables the id column is always "id". See docs/java1/LOCATORS.md.
 */
public final class Locators {

    public static final String SCHEMA = "refapp";

    private Locators() {
    }

    public static String row(String table, UUID id) {
        return SCHEMA + "." + table + "/" + id;
    }
}
