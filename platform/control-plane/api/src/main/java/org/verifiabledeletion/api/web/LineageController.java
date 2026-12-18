package org.verifiabledeletion.api.web;

import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.ResponseStatus;
import org.springframework.web.bind.annotation.RestController;
import org.verifiabledeletion.contracts.Contract;
import org.verifiabledeletion.contracts.ContractValidator;
import org.verifiabledeletion.lineage.DeletionPlan;
import org.verifiabledeletion.lineage.LineageService;
import org.verifiabledeletion.lineage.UploadRecord;
import tools.jackson.databind.json.JsonMapper;

/**
 * Steps 1-3: apps (first of all our reference app) report what an upload created.
 *
 *   POST /api/v1/lineage/uploads                  record one upload and its derived pieces
 *   GET  /api/v1/lineage/subjects/{id}/plan       preview what deleting this subject would remove
 *
 * The upload body is contract 11 (contracts/schemas/11-lineage-upload.schema.json). Like the
 * deletion request, it arrives as a raw String and is validated BEFORE it becomes Java objects.
 */
@RestController
@RequestMapping("/api/v1/lineage")
public class LineageController {

    private final LineageService lineage;
    private final ContractValidator validator;
    private final JsonMapper json;

    public LineageController(LineageService lineage, ContractValidator validator, JsonMapper json) {
        this.lineage = lineage;
        this.validator = validator;
        this.json = json;
    }

    @PostMapping(path = "/uploads", consumes = MediaType.APPLICATION_JSON_VALUE)
    @ResponseStatus(HttpStatus.CREATED)
    public void recordUpload(@RequestBody String body) {
        validator.requireValid(Contract.LINEAGE_UPLOAD, body);
        lineage.recordUpload(json.readValue(body, UploadRecord.class));
    }

    @GetMapping("/subjects/{subjectId}/plan")
    public DeletionPlan plan(@PathVariable String subjectId) {
        return lineage.plan(subjectId);
    }
}
