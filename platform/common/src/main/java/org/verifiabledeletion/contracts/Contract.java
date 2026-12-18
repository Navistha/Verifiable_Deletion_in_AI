package org.verifiabledeletion.contracts;

/**
 * Every message format the project uses, with the schema file that defines it.
 * The schema files live in /contracts/schemas at the repo root (one copy only).
 */
public enum Contract {
    DELETION_REQUEST("01-deletion-request"),
    REQUEST_STATUS_EVENT("02-request-status-event"),
    BUS_ENVELOPE("03-bus-envelope"),
    STORE_DELETE_COMMAND("03a-store-delete-command"),
    STORE_HANDLER_RESULT("04-store-handler-result"),
    UNLEARN_REQUEST("07-unlearn-request"),
    UNLEARN_RESULT("07a-unlearn-result"),
    LINEAGE_UPLOAD("11-lineage-upload");

    private final String fileStem;

    Contract(String fileStem) {
        this.fileStem = fileStem;
    }

    /** For example "01-deletion-request". Example files are named stem + ".valid.json" / ".invalid.json". */
    public String fileStem() {
        return fileStem;
    }

    /** Path of the schema on the classpath (see the resources block in common/pom.xml). */
    public String schemaResource() {
        return "contracts/schemas/" + fileStem + ".schema.json";
    }
}
