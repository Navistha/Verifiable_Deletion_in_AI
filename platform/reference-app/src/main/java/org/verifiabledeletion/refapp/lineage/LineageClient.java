package org.verifiabledeletion.refapp.lineage;

/** Reports an upload's pieces to the control plane's lineage graph. */
public interface LineageClient {

    /**
     * @throws SubjectBeingDeletedException the control plane refuses: this user has a deletion in progress
     * @throws LineageUnavailableException  the control plane could not be reached or failed
     */
    void record(LineageUpload upload);
}
