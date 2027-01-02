package com.filetransfer.node;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collection;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;

/**
 * Thread-safe conflict-free chat store (pure Java 8).
 * - Messages: G-Set union by unique id (immutable content; duplicates never appended).
 * - Deletions: grow-only tombstone set (tombstoned ids never resurrect, never delete disk files).
 * - Starred: last-write-wins by star_ts (millis).
 * - Order: (lamport, id) ascending, immune to wall-clock skew.
 * - Persistence: .tmp + atomic rename + verified .bak backup; main+bak corrupt -> refuse to overwrite.
 */
public class PeerStore {
    public static final int SYNC_BATCH_MAX = 500;

    public static final class MergeResult {
        public int added;
        public int updated;
        public final List<Map<String, Object>> addedMsgs = new ArrayList<Map<String, Object>>();
        public final List<Map<String, Object>> updatedMsgs = new ArrayList<Map<String, Object>>();
        public final List<String> newTombs = new ArrayList<String>();
    }

    private static final Comparator<Map<String, Object>> ORDER = new Comparator<Map<String, Object>>() {
        @Override
        public int compare(Map<String, Object> a, Map<String, Object> b) {
            long la = LdJson.lng(a, "lamport", 0L);
            long lb = LdJson.lng(b, "lamport", 0L);
            if (la < lb) return -1;
            if (la > lb) return 1;
            String ia = LdJson.str(a, "id", "");
            String ib = LdJson.str(b, "id", "");
            return ia.compareTo(ib);
        }
    };

    private final File dataDir;
    private final File historyFile;
    private final File tombFile;
    private final File stateFile;
    private final File fileMapFile;
    private final String nodeId;

    private final Map<String, Map<String, Object>> byId = new LinkedHashMap<String, Map<String, Object>>();
    private final Set<String> tombs = new TreeSet<String>();
    private final Map<String, Integer> fileRetries = new HashMap<String, Integer>();
    private final Map<String, Map<String, Object>> fileMap = new LinkedHashMap<String, Map<String, Object>>();

    private long lamport = 0L;
    private long originSeq = 0L;
    private String bgV = "";
    private volatile boolean loadFailed = false;

    public PeerStore(File dataDir, String nodeId) {
        this.dataDir = dataDir;
        if (!dataDir.isDirectory()) dataDir.mkdirs();
        this.historyFile = new File(dataDir, "history.json");
        this.tombFile = new File(dataDir, "tombstones.json");
        this.stateFile = new File(dataDir, "peer_state.json");
        this.fileMapFile = new File(dataDir, "node_files.json");
        this.nodeId = nodeId == null ? "local" : nodeId;
    }

    private void ensureHealthy() {
        if (loadFailed) throw new IllegalStateException("history load previously failed; refusing to write");
    }

    public String getNodeId() { return nodeId; }
    public synchronized long getLamport() { return lamport; }
    public synchronized long getOriginSeq() { return originSeq; }
    public synchronized String getBgV() { return bgV; }

    public synchronized void setBgV(String v) {
        this.bgV = v == null ? "" : v;
        try { saveStateLocked(); } catch (IOException ignored) { }
    }

    public synchronized void load() {
        byId.clear();
        tombs.clear();
        fileRetries.clear();
        fileMap.clear();
        lamport = 0L;
        originSeq = 0L;
        bgV = "";
        loadFailed = false;

        try {
            if (stateFile.isFile()) {
                Map<String, Object> st = LdJson.parseObj(NodeUtil.readUtf8(stateFile));
                lamport = LdJson.lng(st, "lamport", 0L);
                originSeq = LdJson.lng(st, "origin_seq", 0L);
                bgV = LdJson.str(st, "bg_v", "");
                Object fr = st.get("file_retries");
                if (fr instanceof Map) {
                    for (Map.Entry<String, Object> e : LdJson.asObj(fr).entrySet()) {
                        Object val = e.getValue();
                        if (val instanceof Number) fileRetries.put(e.getKey(), ((Number) val).intValue());
                    }
                }
            }
        } catch (Exception ignored) {
            // peer_state is derived metadata; lamport recovers from message lamports below.
        }

        try {
            if (fileMapFile.isFile()) {
                Map<String, Object> fm = LdJson.parseObj(NodeUtil.readUtf8(fileMapFile));
                for (Map.Entry<String, Object> e : fm.entrySet()) {
                    if (e.getValue() instanceof Map) fileMap.put(e.getKey(), new LinkedHashMap<String, Object>(LdJson.asObj(e.getValue())));
                }
            }
        } catch (Exception ignored) { }

        try {
            if (tombFile.isFile()) {
                for (Object o : LdJson.parseArr(NodeUtil.readUtf8(tombFile))) {
                    if (o instanceof String && ((String) o).length() > 0) tombs.add((String) o);
                }
            }
        } catch (Exception ignored) { }

        List<Object> raw = null;
        boolean mainExists = historyFile.isFile();
        File bakFile = new File(dataDir, historyFile.getName() + ".bak");
        boolean bakExists = bakFile.isFile();
        boolean usedBak = false;
        if (mainExists) raw = tryReadArray(historyFile);
        if (raw == null && bakExists) {
            raw = tryReadArray(bakFile);
            if (raw != null) usedBak = true;
        }
        if (raw == null && (mainExists || bakExists)) {
            loadFailed = true;
            throw new RuntimeException("history.json and backup both unreadable; refusing to overwrite user data");
        }
        if (raw == null) raw = new ArrayList<Object>();

        long maxL = 0L;
        long maxOriginSeq = 0L;
        boolean migrated = usedBak;
        long nowSec = System.currentTimeMillis() / 1000L;
        int index = 0;
        for (Object item : raw) {
            index++;
            if (!(item instanceof Map)) { migrated = true; continue; }
            Map<String, Object> m = new LinkedHashMap<String, Object>(LdJson.asObj(item));
            String id = LdJson.str(m, "id", "");
            if (id.length() == 0) { migrated = true; continue; }
            if (tombs.contains(id)) { migrated = true; continue; }
            if (!m.containsKey("origin_id")) { m.put("origin_id", "legacy"); migrated = true; }
            if (!m.containsKey("origin_seq") || !(m.get("origin_seq") instanceof Number)) { m.put("origin_seq", (long) index); migrated = true; }
            long lmp = LdJson.lng(m, "lamport", 0L);
            if (lmp <= 0) { lmp = index; m.put("lamport", lmp); migrated = true; }
            if (!m.containsKey("star_ts")) { m.put("star_ts", 0L); migrated = true; }
            if (!m.containsKey("starred")) { m.put("starred", false); migrated = true; }
            if (!m.containsKey("ts")) { m.put("ts", nowSec); migrated = true; }
            String type = LdJson.str(m, "type", "text");
            if (!"text".equals(type)) {
                if (!m.containsKey("file_id") || LdJson.str(m, "file_id", "").length() == 0) {
                    m.put("file_id", LdJson.str(m, "saved_name", id));
                    migrated = true;
                }
                if (!m.containsKey("size")) { m.put("size", 0L); migrated = true; }
            }
            byId.put(id, m);
            if (lmp > maxL) maxL = lmp;
            long oseq = LdJson.lng(m, "origin_seq", 0L);
            if (oseq > maxOriginSeq) maxOriginSeq = oseq;
        }
        if (lamport < maxL) lamport = maxL;
        if (originSeq < maxOriginSeq) originSeq = maxOriginSeq;

        try {
            // Always persist (assigns seq 1..N and flushes migrated fields); keeps .bak snapshot first.
            saveHistoryLocked();
            saveTombsLocked();
            saveStateLocked();
            if (migrated) saveHistoryLocked();
        } catch (IOException e) {
            loadFailed = true;
            throw new RuntimeException("failed to persist migrated history: " + e.getMessage(), e);
        }
    }

    private static List<Object> tryReadArray(File f) {
        try {
            return LdJson.parseArr(NodeUtil.readUtf8(f));
        } catch (Exception e) {
            return null;
        }
    }

    private void saveHistoryLocked() throws IOException {
        List<Map<String, Object>> sorted = new ArrayList<Map<String, Object>>(byId.values());
        Collections.sort(sorted, ORDER);
        List<Object> out = new ArrayList<Object>(sorted.size());
        int seq = 1;
        for (Map<String, Object> m : sorted) {
            m.put("seq", (long) seq++);
            out.add(m);
        }
        byte[] bytes = LdJson.stringify(out).getBytes(StandardCharsets.UTF_8);
        NodeUtil.writeAtomic(historyFile, bytes, true);
    }

    private void saveTombsLocked() throws IOException {
        List<String> list = new ArrayList<String>(tombs);
        Collections.sort(list);
        NodeUtil.writeAtomic(tombFile, LdJson.stringify(list).getBytes(StandardCharsets.UTF_8), false);
    }

    private void saveStateLocked() throws IOException {
        Map<String, Object> st = new LinkedHashMap<String, Object>();
        st.put("lamport", lamport);
        st.put("origin_seq", originSeq);
        st.put("bg_v", bgV);
        st.put("file_retries", new LinkedHashMap<String, Object>(fileRetries));
        NodeUtil.writeAtomic(stateFile, LdJson.stringify(st).getBytes(StandardCharsets.UTF_8), false);
    }

    private void saveFileMapLocked() throws IOException {
        NodeUtil.writeAtomic(fileMapFile, LdJson.stringify(fileMap).getBytes(StandardCharsets.UTF_8), false);
    }

    public synchronized List<Map<String, Object>> listMessages() {
        List<Map<String, Object>> sorted = new ArrayList<Map<String, Object>>(byId.size());
        int seq = 1;
        List<Map<String, Object>> refs = new ArrayList<Map<String, Object>>(byId.values());
        Collections.sort(refs, ORDER);
        for (Map<String, Object> m : refs) {
            Map<String, Object> c = new LinkedHashMap<String, Object>(m);
            c.put("seq", (long) seq++);
            sorted.add(c);
        }
        return sorted;
    }

    public synchronized Map<String, Object> getMessage(String id) {
        Map<String, Object> m = byId.get(id);
        return m == null ? null : new LinkedHashMap<String, Object>(m);
    }

    public synchronized boolean hasMessage(String id) {
        return byId.containsKey(id);
    }

    public synchronized boolean hasTombstone(String id) {
        return tombs.contains(id);
    }

    public synchronized List<String> tombstoneIds() {
        List<String> list = new ArrayList<String>(tombs);
        Collections.sort(list);
        return list;
    }

    public synchronized long tick() {
        ensureHealthy();
        lamport++;
        try { saveStateLocked(); } catch (IOException ignored) { }
        return lamport;
    }

    public synchronized long observe(long remoteLamport) {
        if (remoteLamport > lamport) {
            lamport = remoteLamport;
            try { saveStateLocked(); } catch (IOException ignored) { }
        }
        return lamport;
    }

    public synchronized Map<String, Object> createLocalMessage(Map<String, Object> fields) {
        ensureHealthy();
        Map<String, Object> m = new LinkedHashMap<String, Object>(fields);
        String id = LdJson.str(m, "id", "");
        if (id.length() == 0) id = NodeUtil.randomHex(16);
        m.put("id", id);
        String type = LdJson.str(m, "type", "text");
        m.put("type", type);
        m.put("origin_id", LdJson.str(m, "origin_id", nodeId));
        long lmp = tick();
        m.put("lamport", lmp);
        m.put("origin_seq", ++originSeq);
        if (!m.containsKey("ts")) m.put("ts", System.currentTimeMillis() / 1000L);
        if (!m.containsKey("date")) m.put("date", NodeUtil.nowDateStr());
        if (!m.containsKey("timestamp")) m.put("timestamp", NodeUtil.nowHmStr());
        if (!m.containsKey("starred")) m.put("starred", false);
        if (!m.containsKey("star_ts")) m.put("star_ts", 0L);
        if (!"text".equals(type)) {
            if (LdJson.str(m, "file_id", "").length() == 0) m.put("file_id", LdJson.str(m, "saved_name", id));
            if (!m.containsKey("size")) m.put("size", 0L);
        }
        if (!tombs.contains(id)) byId.put(id, m);
        try {
            saveHistoryLocked();
            saveStateLocked();
        } catch (IOException e) {
            throw new RuntimeException("save local message failed: " + e.getMessage(), e);
        }
        return new LinkedHashMap<String, Object>(m);
    }

    public static void validateMessagesOrThrow(Collection<Map<String, Object>> msgs) {
        if (msgs == null) return;
        for (Map<String, Object> m : msgs) {
            if (m == null) throw new IllegalArgumentException("INVALID_MESSAGE");
            String id = LdJson.str(m, "id", "");
            String type = LdJson.str(m, "type", "");
            if (id.length() == 0 || id.length() > 128) throw new IllegalArgumentException("INVALID_MESSAGE");
            if (!("text".equals(type) || "image".equals(type) || "file".equals(type))) {
                throw new IllegalArgumentException("INVALID_MESSAGE");
            }
        }
    }

    public synchronized MergeResult mergeBatch(Collection<Map<String, Object>> msgs, Collection<String> inTombs, Collection<Map<String, Object>> stars) {
        ensureHealthy();
        validateMessagesOrThrow(msgs);
        MergeResult res = new MergeResult();

        if (inTombs != null) {
            for (String tid : inTombs) {
                if (tid == null || tid.length() == 0) continue;
                if (tombs.add(tid)) res.newTombs.add(tid);
                if (byId.remove(tid) != null) res.updated++;
            }
        }

        if (msgs != null) {
            for (Map<String, Object> raw : msgs) {
                Map<String, Object> m = new LinkedHashMap<String, Object>(raw);
                String id = LdJson.str(m, "id", "");
                if (tombs.contains(id)) continue;
                long lmp = LdJson.lng(m, "lamport", 0L);
                if (lmp <= 0) lmp = ++lamport;
                if (lmp > lamport) lamport = lmp;
                m.put("lamport", lmp);
                if (!m.containsKey("origin_id")) m.put("origin_id", "unknown");
                if (!m.containsKey("origin_seq")) m.put("origin_seq", 0L);
                if (!m.containsKey("star_ts")) m.put("star_ts", 0L);
                if (!m.containsKey("starred")) m.put("starred", false);
                if (!m.containsKey("ts")) m.put("ts", System.currentTimeMillis() / 1000L);
                if (!m.containsKey("date")) m.put("date", NodeUtil.nowDateStr());
                if (!m.containsKey("timestamp")) m.put("timestamp", NodeUtil.nowHmStr());
                String type = LdJson.str(m, "type", "text");
                if (!"text".equals(type) && LdJson.str(m, "file_id", "").length() == 0) {
                    m.put("file_id", LdJson.str(m, "saved_name", id));
                }

                Map<String, Object> existing = byId.get(id);
                if (existing == null) {
                    byId.put(id, m);
                    res.added++;
                    res.addedMsgs.add(new LinkedHashMap<String, Object>(m));
                } else {
                    // Immutable content: only LWW star and missing image dimensions may update.
                    boolean changed = mergeStarFields(existing, LdJson.bool(m, "starred", false), LdJson.lng(m, "star_ts", 0L));
                    if (existing.get("nw") == null && m.get("nw") != null) { existing.put("nw", m.get("nw")); changed = true; }
                    if (existing.get("nh") == null && m.get("nh") != null) { existing.put("nh", m.get("nh")); changed = true; }
                    if (changed) {
                        res.updated++;
                        res.updatedMsgs.add(new LinkedHashMap<String, Object>(existing));
                    }
                }
            }
        }

        if (stars != null) {
            for (Map<String, Object> s : stars) {
                String id = LdJson.str(s, "id", "");
                Map<String, Object> existing = byId.get(id);
                if (existing == null) continue;
                boolean changed = mergeStarFields(existing, LdJson.bool(s, "starred", false), LdJson.lng(s, "star_ts", 0L));
                if (changed) {
                    res.updated++;
                    res.updatedMsgs.add(new LinkedHashMap<String, Object>(existing));
                }
            }
        }

        try {
            saveHistoryLocked();
            if (!res.newTombs.isEmpty()) saveTombsLocked();
            saveStateLocked();
        } catch (IOException e) {
            throw new RuntimeException("merge persist failed: " + e.getMessage(), e);
        }
        return res;
    }

    private static boolean mergeStarFields(Map<String, Object> target, boolean newStar, long newTs) {
        long oldTs = LdJson.lng(target, "star_ts", 0L);
        boolean oldStar = LdJson.bool(target, "starred", false);
        if (newTs > oldTs || (newTs == oldTs && newStar && !oldStar)) {
            target.put("starred", newStar);
            target.put("star_ts", newTs);
            return true;
        }
        return false;
    }

    public synchronized boolean setStar(String msgId, boolean starred) {
        ensureHealthy();
        Map<String, Object> m = byId.get(msgId);
        if (m == null) return false;
        long oldTs = LdJson.lng(m, "star_ts", 0L);
        long ts = System.currentTimeMillis();
        if (ts <= oldTs) ts = oldTs + 1;
        m.put("starred", starred);
        m.put("star_ts", ts);
        try {
            saveHistoryLocked();
        } catch (IOException e) {
            throw new RuntimeException("setStar save failed: " + e.getMessage(), e);
        }
        return true;
    }

    public synchronized int deleteBatch(Collection<String> ids) {
        ensureHealthy();
        if (ids == null) return 0;
        int removed = 0;
        for (String id : ids) {
            if (id == null || id.length() == 0) continue;
            if (tombs.add(id)) {
                if (byId.remove(id) != null) removed++;
            }
        }
        try {
            saveHistoryLocked();
            saveTombsLocked();
        } catch (IOException e) {
            throw new RuntimeException("delete save failed: " + e.getMessage(), e);
        }
        return removed;
    }

    public synchronized int clearAll() {
        ensureHealthy();
        List<String> ids = new ArrayList<String>(byId.keySet());
        for (String id : ids) tombs.add(id);
        int n = byId.size();
        byId.clear();
        try {
            saveHistoryLocked();
            saveTombsLocked();
        } catch (IOException e) {
            throw new RuntimeException("clear save failed: " + e.getMessage(), e);
        }
        return n;
    }

    public synchronized Map<String, Object> pullMissing(Collection<String> knownIds, Collection<String> knownTombs, int limit) {
        Set<String> known = new TreeSet<String>();
        if (knownIds != null) known.addAll(knownIds);
        Set<String> knownT = new TreeSet<String>();
        if (knownTombs != null) knownT.addAll(knownTombs);
        int cap = limit <= 0 ? SYNC_BATCH_MAX : Math.min(limit, SYNC_BATCH_MAX);

        List<Map<String, Object>> allSorted = new ArrayList<Map<String, Object>>();
        for (Map<String, Object> m : byId.values()) {
            String id = LdJson.str(m, "id", "");
            if (!known.contains(id) && !tombs.contains(id)) allSorted.add(m);
        }
        Collections.sort(allSorted, ORDER);
        List<Map<String, Object>> page = new ArrayList<Map<String, Object>>();
        for (int i = 0; i < allSorted.size() && i < cap; i++) {
            page.add(new LinkedHashMap<String, Object>(allSorted.get(i)));
        }
        List<String> missingTombs = new ArrayList<String>();
        for (String t : tombs) {
            if (!knownT.contains(t)) missingTombs.add(t);
        }
        Collections.sort(missingTombs);
        Map<String, Object> out = new LinkedHashMap<String, Object>();
        out.put("msgs", page);
        out.put("tombstones", missingTombs);
        out.put("has_more", allSorted.size() > cap);
        return out;
    }

    public synchronized void putFileRecord(String fileId, String path, long size, String state) {
        putFileRecord(fileId, path, size, state, "");
    }

    public synchronized void putFileRecord(String fileId, String path, long size, String state, String sha256) {
        if (fileId == null || fileId.length() == 0) return;
        Map<String, Object> rec = new LinkedHashMap<String, Object>();
        rec.put("path", path == null ? "" : path);
        rec.put("size", size);
        rec.put("state", state);
        String normSha = normalizeSha256(sha256);
        if (normSha.length() > 0) rec.put("sha256", normSha);
        fileMap.put(fileId, rec);
        try { saveFileMapLocked(); } catch (IOException ignored) { }
    }

    private static String normalizeSha256(String val) {
        if (val == null) return "";
        String s = val.trim().toLowerCase(java.util.Locale.ROOT);
        if (s.length() != 64) return "";
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return "";
        }
        return s;
    }

    public synchronized Map<String, Object> findFileBySha256(String sha256, long size) {
        String want = normalizeSha256(sha256);
        if (want.length() == 0) return null;
        for (Map.Entry<String, Map<String, Object>> e : fileMap.entrySet()) {
            Map<String, Object> rec = e.getValue();
            if (rec == null) continue;
            if (!"local_ready".equals(LdJson.str(rec, "state", ""))) continue;
            if (!want.equals(normalizeSha256(LdJson.str(rec, "sha256", "")))) continue;
            String p = LdJson.str(rec, "path", "");
            if (p.length() == 0) continue;
            File f = new File(p);
            if (!f.isFile()) continue;
            long disk = f.length();
            long recSize = LdJson.lng(rec, "size", 0L);
            if (disk != recSize) continue;
            if (size > 0 && disk != size) continue;
            return new LinkedHashMap<String, Object>(rec);
        }
        return null;
    }

    public synchronized Map<String, Object> getFileRecord(String fileId) {
        Map<String, Object> r = fileMap.get(fileId);
        return r == null ? null : new LinkedHashMap<String, Object>(r);
    }

    public synchronized Map<String, Object> allFileRecords() {
        Map<String, Object> copy = new LinkedHashMap<String, Object>();
        for (Map.Entry<String, Map<String, Object>> e : fileMap.entrySet()) {
            copy.put(e.getKey(), new LinkedHashMap<String, Object>(e.getValue()));
        }
        return copy;
    }

    public synchronized int getFileRetry(String fileId) {
        Integer n = fileRetries.get(fileId);
        return n == null ? 0 : n;
    }

    public synchronized void setFileRetry(String fileId, int n) {
        fileRetries.put(fileId, n);
        try { saveStateLocked(); } catch (IOException ignored) { }
    }
}
