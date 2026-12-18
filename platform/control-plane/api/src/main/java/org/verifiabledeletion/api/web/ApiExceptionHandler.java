package org.verifiabledeletion.api.web;

import org.verifiabledeletion.lineage.UploadInProgressException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.http.HttpStatus;
import org.springframework.http.ProblemDetail;
import org.springframework.http.converter.HttpMessageNotReadableException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.verifiabledeletion.api.request.IllegalActionException;
import org.verifiabledeletion.api.request.InvalidRequestException;
import org.verifiabledeletion.api.request.OpenRequestExistsException;
import org.verifiabledeletion.api.request.RequestNotFoundException;
import org.verifiabledeletion.contracts.ContractViolationException;
import org.verifiabledeletion.lineage.SubjectFrozenException;

/**
 * Turns our exceptions into proper HTTP errors (RFC 9457 "problem details" JSON),
 * instead of a generic 500 for everything.
 *
 *   400  the body is wrong (breaks a contract, bad deadline, unreadable JSON)
 *   404  no such request
 *   409  the request is fine but clashes with the current state (subject frozen,
 *        an open request already exists, action not allowed in this status)
 */
@RestControllerAdvice
public class ApiExceptionHandler {

    private static final Logger log = LoggerFactory.getLogger(ApiExceptionHandler.class);

    @ExceptionHandler(ContractViolationException.class)
    ProblemDetail contractViolation(ContractViolationException e) {
        ProblemDetail problem = ProblemDetail.forStatusAndDetail(HttpStatus.BAD_REQUEST, "Message breaks " + e.contract());
        problem.setProperty("problems", e.problems());
        return problem;
    }

    @ExceptionHandler({InvalidRequestException.class, IllegalArgumentException.class})
    ProblemDetail badRequest(RuntimeException e) {
        return ProblemDetail.forStatusAndDetail(HttpStatus.BAD_REQUEST, e.getMessage());
    }

    @ExceptionHandler(HttpMessageNotReadableException.class)
    ProblemDetail unreadable(HttpMessageNotReadableException e) {
        // Do not echo the parser's message: it can contain parts of the body.
        return ProblemDetail.forStatusAndDetail(HttpStatus.BAD_REQUEST, "Request body is not readable JSON of the expected shape");
    }

    @ExceptionHandler(RequestNotFoundException.class)
    ProblemDetail notFound(RequestNotFoundException e) {
        return ProblemDetail.forStatusAndDetail(HttpStatus.NOT_FOUND, e.getMessage());
    }

    @ExceptionHandler(OpenRequestExistsException.class)
    ProblemDetail openRequestExists(OpenRequestExistsException e) {
        ProblemDetail problem = ProblemDetail.forStatusAndDetail(HttpStatus.CONFLICT, e.getMessage());
        problem.setProperty("existingRequestId", e.existingRequestId());
        return problem;
    }

    @ExceptionHandler({SubjectFrozenException.class, IllegalActionException.class, UploadInProgressException.class})
    ProblemDetail conflict(RuntimeException e) {
        return ProblemDetail.forStatusAndDetail(HttpStatus.CONFLICT, e.getMessage());
    }

    /**
     * A unique index refused a row. The usual cause: two requests for the same subject arrived at
     * the same moment, both passed the "no open request" check, and the database stopped the second.
     */
    @ExceptionHandler(DataIntegrityViolationException.class)
    ProblemDetail integrity(DataIntegrityViolationException e) {
        log.info("Refused by a database constraint: {}", e.getMostSpecificCause().getMessage());
        return ProblemDetail.forStatusAndDetail(HttpStatus.CONFLICT,
                "Conflicts with existing data (for example another open request for this subject); retry later");
    }
}
