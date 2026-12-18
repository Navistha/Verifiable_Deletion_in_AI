package org.verifiabledeletion.refapp.web;

import org.springframework.http.HttpStatus;
import org.springframework.http.ProblemDetail;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.verifiabledeletion.refapp.ingest.StorageUnavailableException;
import org.verifiabledeletion.refapp.lineage.LineageUnavailableException;
import org.verifiabledeletion.refapp.lineage.SubjectBeingDeletedException;

/** 400 bad input, 409 user is being deleted, 503 lineage graph or a store unreachable (safe to retry). */
@RestControllerAdvice
public class RefAppExceptionHandler {

    @ExceptionHandler(IllegalArgumentException.class)
    ProblemDetail badInput(IllegalArgumentException e) {
        return ProblemDetail.forStatusAndDetail(HttpStatus.BAD_REQUEST, e.getMessage());
    }

    @ExceptionHandler(SubjectBeingDeletedException.class)
    ProblemDetail beingDeleted(SubjectBeingDeletedException e) {
        return ProblemDetail.forStatusAndDetail(HttpStatus.CONFLICT, e.getMessage());
    }

    @ExceptionHandler(StorageUnavailableException.class)
    ProblemDetail storageDown(StorageUnavailableException e) {
        return ProblemDetail.forStatusAndDetail(HttpStatus.SERVICE_UNAVAILABLE, e.getMessage());
    }

    @ExceptionHandler(LineageUnavailableException.class)
    ProblemDetail lineageDown(LineageUnavailableException e) {
        return ProblemDetail.forStatusAndDetail(HttpStatus.SERVICE_UNAVAILABLE,
                "Upload refused: the lineage graph could not record it, and we never store what it cannot track");
    }
}
