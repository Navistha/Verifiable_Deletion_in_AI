package org.verifiabledeletion.contracts;

import java.util.List;

/** Thrown when an incoming message does not match its JSON Schema. */
public class ContractViolationException extends RuntimeException {

    private final transient Contract contract;
    private final List<String> problems;

    public ContractViolationException(Contract contract, List<String> problems) {
        super(contract + " violated: " + String.join("; ", problems));
        this.contract = contract;
        this.problems = List.copyOf(problems);
    }

    public Contract contract() {
        return contract;
    }

    public List<String> problems() {
        return problems;
    }
}
