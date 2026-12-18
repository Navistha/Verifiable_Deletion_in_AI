import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;

/**
 * Scores deletion tools against ground truth. Plain Java, no libraries, one file:
 *
 *   java Score.java <run folder>
 *   java Score.java --self-test          (scores score/fixtures and checks the numbers)
 *
 * A run folder holds (formats in ../README.md):
 *   ground-truth.csv     every piece of every synthetic user BEFORE any deletion, from the scanners
 *   after-<tool>.csv     every piece still present AFTER that tool handled the deletion requests
 *   claims.csv           what each tool SAID about each subject (completed? what evidence?)
 *
 * It prints one Markdown table per tool. It never decides who "wins": it counts.
 */
public class Score {

    /** One row of the ground truth: this subject's data includes this piece. A shared piece has one row per owner. */
    record Piece(String subject, String store, String kind, String locator) {
        String key() {
            return store + "|" + locator;
        }

        boolean derived() {
            return !kind.equals("DOCUMENT");
        }
    }

    record Claim(String tool, String subject, boolean claimedComplete, String evidence) {
    }

    record Ratio(int hit, int total) {
        String percent() {
            return total == 0 ? "n/a" : String.format("%d/%d (%.0f%%)", hit, total, 100.0 * hit / total);
        }
    }

    record ToolScore(String tool, Ratio coverage, Ratio derivedCoverage, Map<String, Ratio> perStore,
                     int sharedWronglyRemoved, int sharedTotal, List<String> falseCompletions,
                     Map<String, String> evidence) {
    }

    public static void main(String[] args) throws IOException {
        if (args.length == 1 && args[0].equals("--self-test")) {
            // Works from studies/fides-comparison or from its score/ folder.
            selfTest(Files.isDirectory(Path.of("fixtures")) ? Path.of("fixtures") : Path.of("score", "fixtures"));
            return;
        }
        if (args.length != 1) {
            System.err.println("usage: java Score.java <run folder> | --self-test");
            System.exit(2);
        }
        for (ToolScore s : scoreRun(Path.of(args[0]))) {
            System.out.println(markdown(s));
        }
    }

    static List<ToolScore> scoreRun(Path run) throws IOException {
        List<Piece> truth = readTruth(run.resolve("ground-truth.csv"));
        List<Claim> claims = Files.exists(run.resolve("claims.csv")) ? readClaims(run.resolve("claims.csv")) : List.of();
        List<ToolScore> scores = new ArrayList<>();
        try (var files = Files.list(run)) {
            for (Path after : files.filter(p -> p.getFileName().toString().matches("after-.+\\.csv")).sorted().toList()) {
                String tool = after.getFileName().toString().replaceAll("^after-(.+)\\.csv$", "$1");
                scores.add(score(tool, truth, readKeys(after), claims));
            }
        }
        if (truth.isEmpty() || scores.isEmpty()) {
            throw new IllegalArgumentException("Need ground truth and at least one after-<tool>.csv");
        }
        return scores;
    }

    /**
     * The scoring rules, in one place. "Deleted subjects" are the ones the tool was asked to delete
     * (they appear in claims.csv for that tool). Each piece is counted once, however many owners it has.
     *
     *   must go          every owner of the piece was deleted: it should be gone afterwards
     *   must stay        at least one owner was NOT deleted: removing it destroys someone else's data
     *   coverage         share of "must go" pieces that are gone
     *   derived coverage the same, for everything that is not an uploaded document
     *   wrongly removed  "must stay" pieces that are gone (over-deletion)
     *   false completion the tool said "complete" for a subject while one of its "must go" pieces remains
     */
    static ToolScore score(String tool, List<Piece> truth, Set<String> remaining, List<Claim> claims) {
        Set<String> deletedSubjects = new HashSet<>();
        Map<String, String> evidence = new TreeMap<>();
        for (Claim c : claims) {
            if (c.tool().equals(tool)) {
                deletedSubjects.add(c.subject());
                evidence.merge(c.evidence(), c.subject(), (a, b) -> a + ", " + b);
            }
        }
        if (deletedSubjects.isEmpty()) {
            throw new IllegalArgumentException("No requests in claims.csv for " + tool);
        }
        Map<String, Piece> pieces = new LinkedHashMap<>();
        Map<String, Set<String>> owners = new HashMap<>();
        for (Piece p : truth) {
            pieces.putIfAbsent(p.key(), p);
            owners.computeIfAbsent(p.key(), k -> new HashSet<>()).add(p.subject());
        }
        int hit = 0, total = 0, dHit = 0, dTotal = 0, stayGone = 0, stayTotal = 0;
        Map<String, int[]> perStore = new TreeMap<>();
        Set<String> dirtySubjects = new HashSet<>();
        for (Piece p : pieces.values()) {
            Set<String> own = owners.get(p.key());
            if (own.stream().noneMatch(deletedSubjects::contains)) {
                continue; // nobody asked to delete this piece; not this tool's business
            }
            boolean gone = !remaining.contains(p.key());
            if (!deletedSubjects.containsAll(own)) {
                stayTotal++;
                if (gone) {
                    stayGone++;
                }
                continue;
            }
            total++;
            int[] s = perStore.computeIfAbsent(p.store(), k -> new int[2]);
            s[1]++;
            if (gone) {
                hit++;
                s[0]++;
            } else {
                dirtySubjects.addAll(own);
            }
            if (p.derived()) {
                dTotal++;
                if (gone) {
                    dHit++;
                }
            }
        }
        List<String> falseCompletions = claims.stream()
                .filter(c -> c.tool().equals(tool) && c.claimedComplete() && dirtySubjects.contains(c.subject()))
                .map(Claim::subject).toList();
        Map<String, Ratio> stores = new LinkedHashMap<>();
        perStore.forEach((k, v) -> stores.put(k, new Ratio(v[0], v[1])));
        return new ToolScore(tool, new Ratio(hit, total), new Ratio(dHit, dTotal), stores,
                stayGone, stayTotal, falseCompletions, evidence);
    }

    static String markdown(ToolScore s) {
        StringBuilder out = new StringBuilder("### " + s.tool() + "\n\n| Measure | Value |\n| --- | --- |\n");
        out.append("| Coverage (pieces that must go, gone) | ").append(s.coverage().percent()).append(" |\n");
        out.append("| Derived data coverage | ").append(s.derivedCoverage().percent()).append(" |\n");
        s.perStore().forEach((store, r) -> out.append("| &nbsp; store ").append(store).append(" | ").append(r.percent()).append(" |\n"));
        out.append("| Other users' pieces wrongly removed | ").append(s.sharedWronglyRemoved()).append(" of ").append(s.sharedTotal()).append(" |\n");
        out.append("| Claimed complete while data remained | ")
                .append(s.falseCompletions().isEmpty() ? "none" : String.join(", ", s.falseCompletions())).append(" |\n");
        s.evidence().forEach((kind, subjects) -> out.append("| Evidence \"").append(kind).append("\" | ").append(subjects).append(" |\n"));
        return out.toString();
    }

    // ------------------------------------------------------------------ CSV (simple: no commas inside fields)

    static List<Piece> readTruth(Path file) throws IOException {
        List<Piece> pieces = new ArrayList<>();
        for (String[] row : rows(file, "subject,store,kind,locator")) {
            pieces.add(new Piece(row[0], row[1], row[2], row[3]));
        }
        return pieces;
    }

    static Set<String> readKeys(Path file) throws IOException {
        Set<String> keys = new HashSet<>();
        for (String[] row : rows(file, "store,locator")) {
            keys.add(row[0] + "|" + row[1]);
        }
        return keys;
    }

    static List<Claim> readClaims(Path file) throws IOException {
        List<Claim> claims = new ArrayList<>();
        for (String[] row : rows(file, "tool,subject,claimed_complete,evidence")) {
            if (!row[2].equalsIgnoreCase("true") && !row[2].equalsIgnoreCase("false")) {
                throw new IllegalArgumentException(file + ": claimed_complete must be true or false");
            }
            claims.add(new Claim(row[0], row[1], Boolean.parseBoolean(row[2]), row[3]));
        }
        return claims;
    }

    private static List<String[]> rows(Path file, String header) throws IOException {
        int columns = header.split(",").length;
        List<String[]> rows = new ArrayList<>();
        List<String> lines = Files.readAllLines(file);
        if (lines.isEmpty() || !lines.getFirst().strip().equals(header)) {
            throw new IllegalArgumentException(file + ": expected header " + header);
        }
        for (int i = 1; i < lines.size(); i++) { // line 0 is the header
            String line = lines.get(i).strip();
            if (line.isEmpty() || line.startsWith("#")) {
                continue;
            }
            String[] row = line.split(",", -1);
            if (row.length != columns) {
                throw new IllegalArgumentException(file + " line " + (i + 1) + ": expected " + columns + " columns, got " + row.length);
            }
            rows.add(row);
        }
        return rows;
    }

    // ------------------------------------------------------------------ self-test

    private static void selfTest(Path fixtures) throws IOException {
        Map<String, ToolScore> byTool = new HashMap<>();
        for (ToolScore s : scoreRun(fixtures)) {
            byTool.put(s.tool(), s);
        }
        ToolScore lineage = byTool.get("lineage");
        ToolScore fides = byTool.get("fides");
        check(lineage.coverage().equals(new Ratio(6, 6)), "lineage coverage 6/6, got " + lineage.coverage());
        check(lineage.sharedWronglyRemoved() == 0, "lineage removes no shared piece");
        check(lineage.falseCompletions().isEmpty(), "lineage has no false completion");
        check(fides.coverage().equals(new Ratio(2, 6)), "fides coverage 2/6, got " + fides.coverage());
        check(fides.derivedCoverage().equals(new Ratio(2, 4)), "fides derived 2/4, got " + fides.derivedCoverage());
        check(fides.perStore().get("minio").equals(new Ratio(0, 2)), "fides minio 0/2");
        check(fides.sharedWronglyRemoved() == 1, "fides removed the chunk carol still owns");
        check(lineage.coverage().total() == 6, "the chunk alice and bob both owned counts once");
        check(fides.falseCompletions().equals(List.of("alice", "bob")), "fides claimed complete for both, got " + fides.falseCompletions());
        System.out.println(markdown(lineage));
        System.out.println(markdown(fides));
        System.out.println("self-test passed");
    }

    private static void check(boolean ok, String what) {
        if (!ok) {
            throw new AssertionError("self-test failed: " + what);
        }
    }
}
