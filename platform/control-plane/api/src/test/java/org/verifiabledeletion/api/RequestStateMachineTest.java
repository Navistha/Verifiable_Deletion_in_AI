package org.verifiabledeletion.api;

import org.junit.jupiter.api.Test;
import org.verifiabledeletion.api.request.RequestStateMachine;
import org.verifiabledeletion.contracts.RequestStatus;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.verifiabledeletion.contracts.RequestStatus.*;

class RequestStateMachineTest {

    @Test
    void normalPathIsAllowed() {
        RequestStateMachine.check(RECEIVED, FANNED_OUT);
        RequestStateMachine.check(FANNED_OUT, VERIFIED);
    }

    @Test
    void terminalStatesHaveNoWayOut() {
        for (RequestStatus terminal : new RequestStatus[]{VERIFIED, FAILED, EXPIRED}) {
            assertThat(RequestStateMachine.isTerminal(terminal)).isTrue();
            for (RequestStatus any : RequestStatus.values()) {
                assertThat(RequestStateMachine.canMove(terminal, any)).as(terminal + " -> " + any).isFalse();
            }
        }
    }

    @Test
    void skippingStraightFromReceivedToPartiallyDoneIsRejected() {
        assertThatThrownBy(() -> RequestStateMachine.check(RECEIVED, PARTIALLY_DONE))
                .isInstanceOf(IllegalStateException.class);
    }
}
