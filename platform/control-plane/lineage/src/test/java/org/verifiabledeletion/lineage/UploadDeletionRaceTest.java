package org.verifiabledeletion.lineage;

import static org.assertj.core.api.Assertions.assertThatThrownBy;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.jdbc.test.autoconfigure.AutoConfigureTestDatabase;
import org.springframework.boot.jdbc.test.autoconfigure.JdbcTest;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionTemplate;

import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * The upload-versus-deletion race (review F13), played out step by step on two threads with
 * two real database connections, so the outcome does not depend on luck:
 *
 *   thread U (upload)                       thread D (deletion)
 *   begin; record the upload ...
 *   ... and HOLD before commit  ----------> begin; freeze()   <- must WAIT here for U's row lock
 *   commit                                  ... freeze continues; plan() now SEES U's pieces
 *
 * Without the row lock in recordUpload, D would plan without U's pieces, and those pieces
 * would survive the deletion. The test fails if D finishes while U still holds its lock, or
 * if D's plan misses U's document.
 *
 * Not wrapped in a test transaction (NOT_SUPPORTED): each thread must commit for real.
 */
@JdbcTest
@AutoConfigureTestDatabase(replace = AutoConfigureTestDatabase.Replace.NONE)
@Transactional(propagation = Propagation.NOT_SUPPORTED)
class UploadDeletionRaceTest {

    @Autowired
    LineageService lineage;

    @Autowired
    TransactionTemplate tx;

    private static UploadRecord upload(String subject, String doc) {
        return new UploadRecord(subject, Piece.of(PieceKind.DOCUMENT, "minio", "uploads/" + doc, null),
                List.of(Piece.of(PieceKind.CHUNK, "postgres", "chunks:" + doc, null)));
    }

    private void race(String subject, boolean subjectKnownBefore) throws Exception {
        if (subjectKnownBefore) {
            lineage.recordUpload(upload(subject, subject + "-first"));
        }
        CountDownLatch uploadHoldsLock = new CountDownLatch(1);
        CountDownLatch releaseUpload = new CountDownLatch(1);

        CompletableFuture<Void> uploadThread = CompletableFuture.runAsync(() -> tx.executeWithoutResult(s -> {
            lineage.recordUpload(upload(subject, subject + "-racing"));
            uploadHoldsLock.countDown();
            await(releaseUpload);
        }));
        assertThat(uploadHoldsLock.await(10, TimeUnit.SECONDS)).isTrue();

        CompletableFuture<DeletionPlan> deletionThread = CompletableFuture.supplyAsync(() -> tx.execute(s -> {
            lineage.freeze(subject);
            return lineage.plan(subject);
        }));

        Thread.sleep(500);
        assertThat(deletionThread.isDone())
                .as("freeze must wait while an upload for the same subject is uncommitted")
                .isFalse();

        releaseUpload.countDown();
        uploadThread.get(10, TimeUnit.SECONDS);
        DeletionPlan plan = deletionThread.get(10, TimeUnit.SECONDS);

        assertThat(plan.toDelete().get("minio")).extracting(LineageEntry::locator)
                .contains("uploads/" + subject + "-racing");
        assertThat(plan.toDelete().get("postgres")).extracting(LineageEntry::locator)
                .contains("chunks:" + subject + "-racing");
    }

    @Test
    void deletionWaitsForAnUploadInProgressAndThenIncludesIt() throws Exception {
        race("race-known", true);
    }

    @Test
    void sameForASubjectSeenForTheFirstTimeByThatUpload() throws Exception {
        race("race-new", false);
    }

    @Test
    void uploadThatStartsAfterTheFreezeIsRefused() {
        lineage.recordUpload(upload("race-late", "a"));
        tx.executeWithoutResult(s -> lineage.freeze("race-late"));

        org.assertj.core.api.Assertions.assertThatThrownBy(() -> lineage.recordUpload(upload("race-late", "b")))
                .isInstanceOf(SubjectFrozenException.class);
    }

    private static void await(CountDownLatch latch) {
        try {
            if (!latch.await(10, TimeUnit.SECONDS)) {
                throw new IllegalStateException("test timed out");
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException(e);
        }
    }

    @Autowired
    JdbcClient jdbc;

    @Test
    void deletionCannotPassTheGapBetweenLineageAndPhysicalWrites() {
        String subject = "upload-gap";
        tx.executeWithoutResult(status -> {
            boolean held = jdbc.sql("select pg_try_advisory_xact_lock_shared(hashtextextended(:subject, 78104))")
                    .param("subject", subject).query(Boolean.class).single();
            assertThat(held).isTrue();
            var attempt = CompletableFuture.runAsync(() -> lineage.freeze(subject));
            assertThatThrownBy(() -> attempt.get(10, TimeUnit.SECONDS))
                    .hasCauseInstanceOf(UploadInProgressException.class);
        });
        lineage.freeze(subject);
    }
}
