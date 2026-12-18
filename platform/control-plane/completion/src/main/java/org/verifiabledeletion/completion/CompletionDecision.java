package org.verifiabledeletion.completion;

import java.util.List;

/**
 * The verified-completion rule's answer.
 *
 * @param verdict  WAITING (keep going), VERIFIED (done and proven), PARTIALLY_DONE (stuck: needs a human)
 * @param reasons  plain-language reasons, one per store or condition that decided the verdict
 */
public record CompletionDecision(Verdict verdict, List<String> reasons) {

    public enum Verdict { WAITING, VERIFIED, PARTIALLY_DONE }

    public CompletionDecision {
        reasons = List.copyOf(reasons);
    }
}
