package org.verifiabledeletion.adapters;

import org.verifiabledeletion.lineage.UploadRecord;

import java.util.List;

/**
 * Rebuilds the lineage of one user in one app from that app's own tables.
 *
 * Read-only: an adapter only ever runs SELECT. It returns one contract 11 upload per document
 * the user uploaded, listing every piece the app's records lead to.
 */
public interface AppAdapter {

    /** Short name used on the command line: openwebui, dify, ragflow. */
    String app();

    /**
     * The release whose source the queries were written against. An ASSUMPTION until ml1 pins
     * the deployed version; if it differs, re-check the queries against that version's models.
     */
    String assumedVersion();

    List<UploadRecord> rebuild(String subjectId);

    /** What this adapter knows it cannot see. Printed with every run, and part of the results. */
    List<String> knownGaps();
}
