package org.verifiabledeletion.api.request;

import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.verifiabledeletion.api.config.DeletionProperties;

import java.time.Clock;

/** Timers. Each tick is one short transaction inside DeletionService. */
@Component
public class MaintenanceJobs {

    private final DeletionService deletions;
    private final DeletionRequestRepository repo;
    private final DeletionProperties props;
    private final Clock clock;

    public MaintenanceJobs(DeletionService deletions, DeletionRequestRepository repo, DeletionProperties props, Clock clock) {
        this.deletions = deletions;
        this.repo = repo;
        this.props = props;
        this.clock = clock;
    }

    @Scheduled(fixedDelayString = "${vd.deletion.jobs-interval:5s}")
    public void retryDueStores() {
        deletions.retryDue();
    }

    @Scheduled(fixedDelayString = "${vd.deletion.jobs-interval:5s}")
    public void expireOverdueRequests() {
        deletions.expireOverdue();
    }

    /** Retention (when enabled): file a follow-up request for pieces whose retention date has come. */
    @Scheduled(fixedDelayString = "${vd.deletion.jobs-interval:5s}")
    public void releaseEndedRetention() {
        for (java.util.UUID heldBy : deletions.dueRetentionReleases()) {
            try {
                deletions.releaseRetention(heldBy);
            } catch (RuntimeException e) {
                // One bad row must not stop the others; it is tried again on the next tick.
                org.slf4j.LoggerFactory.getLogger(MaintenanceJobs.class)
                        .warn("Could not release retained pieces of request {}: {}", heldBy, e.getMessage());
            }
        }
    }

    /** The de-duplication table would otherwise grow by one row per result message, forever. */
    @Scheduled(fixedDelayString = "${vd.bus.outbox-purge-interval:1h}")
    public void forgetOldMessageIds() {
        repo.purgeProcessed(clock.instant().minus(props.processedRetention()));
    }
}
