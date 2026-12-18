package org.verifiabledeletion.api.config;

import org.springframework.boot.context.properties.ConfigurationProperties;

import org.verifiabledeletion.completion.UnlearningPolicy;

import java.time.Duration;

/**
 * Settings under "vd.deletion" in application.yml.
 *
 * @param unlearningPolicy   what an unproven unlearning does to a request (STRICT by default; ml3 decides)
 * @param unlearningSilence  how long a model may stay silent before the unlearn request is sent again.
 *                           Unlearning can take hours (a retrain), so the store backoff (seconds) would
 *                           give up on a model that is still working. 12 hours by default.
 * @param processedRetention how long ids of handled result messages are remembered for de-duplication.
 *                           Must be far longer than any redelivery could take; 30 days by default.
 */
@ConfigurationProperties("vd.deletion")
public record DeletionProperties(Duration defaultDeadline, String pseudonymSecret, Duration jobsInterval,
                                 Duration processedRetention, UnlearningPolicy unlearningPolicy,
                                 Duration unlearningSilence) {

    public DeletionProperties {
        if (defaultDeadline == null) {
            defaultDeadline = Duration.ofDays(30);
        }
        if (jobsInterval == null) {
            jobsInterval = Duration.ofSeconds(5);
        }
        if (unlearningPolicy == null) {
            unlearningPolicy = UnlearningPolicy.STRICT;
        }
        if (unlearningSilence == null) {
            unlearningSilence = Duration.ofHours(12);
        }
        if (processedRetention == null) {
            processedRetention = Duration.ofDays(30);
        }
    }
}
