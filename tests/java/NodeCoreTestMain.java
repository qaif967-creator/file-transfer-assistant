import com.filetransfer.node.LdJson;
import com.filetransfer.node.NodeUtil;
import com.filetransfer.node.PeerStore;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Standalone JVM test harness for pure-Java node data core. Writes JSON report compatible with task-runner. */
public class NodeCoreTestMain {
    private interface CaseFn { void run(File dir) throws Exception; }
    private static final List<Map<String, Object>> RESULTS = new ArrayList<Map<String, Object>>();
    private static File root;

    public static void main(String[] args) throws Exception {
        root = new File(args[0]);
        root.mkdirs();
        File reportFile = new File(args[1]);
        run("T002_ldjson_roundtrip_unicode_escape", new CaseFn() { public void run(File d) throws Exception { tJsonRoundtrip(d); } });
        run("T002_ldjson_reject_truncated", new CaseFn() { public void run(File d) throws Exception { tJsonReject(d); } });
        run("T002_peerstore_dedup_idempotent", new CaseFn() { public void run(File d) throws Exception { tDedup(d); } });
        run("T002_tombstone_blocks_late_msg", new CaseFn() { public void run(File d) throws Exception { tTomb(d); } });
        run("T002_star_lww_by_star_ts", new CaseFn() { public void run(File d) throws Exception { tStarLww(d); } });
        run("T002_lamport_order_deterministic_under_skew", new CaseFn() { public void run(File d) throws Exception { tLamportOrder(d); } });
        run("T002_lamport_advances_after_remote_50", new CaseFn() { public void run(File d) throws Exception { tLamportAdvance(d); } });
        run("T002_bak_fallback_and_double_corrupt_refuse", new CaseFn() { public void run(File d) throws Exception { tBak(d); } });
        run("T002_legacy_migration_fields_filled", new CaseFn() { public void run(File d) throws Exception { tMigration(d); } });

        int passed = 0, failed = 0;
        for (Map<String, Object> r : RESULTS) {
            if ("passed".equals(r.get("status"))) passed++; else failed++;
        }
        Map<String, Object> out = new LinkedHashMap<String, Object>();
        out.put("tests", RESULTS);
        out.put("passed", (long) passed);
        out.put("failed", (long) failed);
        out.put("total", (long) RESULTS.size());
        reportFile.getParentFile().mkdirs();
        NodeUtil.writeUtf8Plain(reportFile, LdJson.stringify(out));
        System.out.println("JAVA CORE SUMMARY passed=" + passed + " failed=" + failed);
        System.exit(failed == 0 ? 0 : 1);
    }

    private static void run(String name, CaseFn fn) {
        Map<String, Object> r = new LinkedHashMap<String, Object>();
        r.put("name", name);
        File d = new File(root, name);
        deleteDir(d);
        d.mkdirs();
        try {
            fn.run(d);
            r.put("status", "passed");
            System.out.println("[JAVA PASS] " + name);
        } catch (Throwable t) {
            r.put("status", "failed");
            r.put("error", t.toString());
            System.out.println("[JAVA FAIL] " + name + ": " + t);
            t.printStackTrace(System.out);
        }
        RESULTS.add(r);
    }

    private static void check(boolean cond, String msg) {
        if (!cond) throw new AssertionError(msg);
    }

    private static Map<String, Object> textMsg(String id, long lamport, String content) {
        Map<String, Object> m = new LinkedHashMap<String, Object>();
        m.put("id", id);
        m.put("type", "text");
        m.put("sender_id", "u1");
        m.put("device_name", "设备A");
        m.put("content", content);
        m.put("lamport", lamport);
        m.put("ts", 1700000000L);
        return m;
    }

    private static void tJsonRoundtrip(File d) throws Exception {
        Map<String, Object> m = new LinkedHashMap<String, Object>();
        m.put("s", "中文\"引号\"\\反斜杠\n换行\t制表\u0001控制😀");
        m.put("n", -1234567890123L);
        m.put("b", true);
        m.put("nil", null);
        m.put("arr", Arrays.asList(1L, "二", false));
        String s = LdJson.stringify(m);
        Map<String, Object> back = LdJson.parseObj(s);
        check(LdJson.str(back, "s", "").equals(m.get("s")), "unicode roundtrip mismatch: " + LdJson.str(back, "s", ""));
        check(LdJson.lng(back, "n", 0) == -1234567890123L, "long mismatch");
        check(LdJson.bool(back, "b", false), "bool mismatch");
        check(back.containsKey("nil") && back.get("nil") == null, "null mismatch");
        check(LdJson.asArr(back.get("arr")).size() == 3, "array size");
    }

    private static void tJsonReject(File d) throws Exception {
        String[] bad = {"{\"a\":1", "[1,2", "{\"a\": tru}", "\"unclosed", "{\"a\":01}", "{} trailing"};
        int rejected = 0;
        for (String s : bad) {
            try { LdJson.parse(s); } catch (Exception e) { rejected++; }
        }
        check(rejected == bad.length, "expected all " + bad.length + " bad json rejected, got " + rejected);
    }

    private static void tDedup(File d) {
        PeerStore st = new PeerStore(d, "nodeA");
        st.load();
        List<Map<String, Object>> batch = new ArrayList<Map<String, Object>>();
        batch.add(textMsg("id-1", 1, "hello"));
        st.mergeBatch(batch, null, null);
        st.mergeBatch(batch, null, null);
        st.mergeBatch(batch, null, null);
        check(st.listMessages().size() == 1, "duplicate push produced duplicate messages: " + st.listMessages().size());
        // Reload from disk to verify persistence dedup too
        PeerStore st2 = new PeerStore(d, "nodeA");
        st2.load();
        check(st2.listMessages().size() == 1, "after reload count != 1");
    }

    private static void tTomb(File d) {
        PeerStore st = new PeerStore(d, "nodeA");
        st.load();
        st.mergeBatch(Arrays.asList(textMsg("m1", 1, "keep"), textMsg("m2", 2, "delete me")), null, null);
        st.deleteBatch(Arrays.asList("m2"));
        check(st.listMessages().size() == 1, "m2 not deleted");
        // Late old message push arrives after delete
        st.mergeBatch(Arrays.asList(textMsg("m2", 2, "delete me")), null, null);
        st.mergeBatch(Arrays.asList(textMsg("m2", 5, "delete me again")), null, null);
        check(st.listMessages().size() == 1 && st.getMessage("m2") == null, "tombstoned message resurrected!");
        check(st.hasTombstone("m2"), "tombstone missing");
    }

    private static void tStarLww(File d) {
        PeerStore st = new PeerStore(d, "nodeA");
        st.load();
        Map<String, Object> m = textMsg("s1", 1, "star me");
        m.put("starred", false);
        m.put("star_ts", 1000L);
        st.mergeBatch(Arrays.asList(m), null, null);
        // Newer star=true ts=2000 wins
        Map<String, Object> newer = new LinkedHashMap<String, Object>();
        newer.put("id", "s1"); newer.put("starred", true); newer.put("star_ts", 2000L);
        Map<String, Object> older = new LinkedHashMap<String, Object>();
        older.put("id", "s1"); older.put("starred", false); older.put("star_ts", 1500L);
        st.mergeBatch(null, null, Arrays.asList(older, newer));
        check(st.getMessage("s1") != null && LdJson.bool(st.getMessage("s1"), "starred", false), "newer star=true should win over older false");
        // Late older star=false arrives after newer -> must not overwrite
        Map<String, Object> stale = new LinkedHashMap<String, Object>();
        stale.put("id", "s1"); stale.put("starred", false); stale.put("star_ts", 1999L);
        st.mergeBatch(null, null, Arrays.asList(stale));
        check(LdJson.bool(st.getMessage("s1"), "starred", false), "stale star=false overwrote newer star");
    }

    private static void tLamportOrder(File d) {
        List<Map<String, Object>> msgs = new ArrayList<Map<String, Object>>();
        msgs.add(textMsg("aaa", 10, "c"));
        msgs.add(textMsg("bbb", 5, "b"));
        msgs.add(textMsg("ccc", 5, "a"));
        msgs.add(textMsg("ddd", 20, "d"));
        PeerStore s1 = new PeerStore(new File(d, "s1"), "n1");
        s1.load();
        s1.mergeBatch(Arrays.asList(msgs.get(0), msgs.get(1)), null, null);
        s1.mergeBatch(Arrays.asList(msgs.get(2), msgs.get(3)), null, null);
        PeerStore s2 = new PeerStore(new File(d, "s2"), "n2");
        s2.load();
        // Same set in different arrival order
        s2.mergeBatch(Arrays.asList(msgs.get(3), msgs.get(2)), null, null);
        s2.mergeBatch(Arrays.asList(msgs.get(1), msgs.get(0)), null, null);
        List<Map<String, Object>> l1 = s1.listMessages(), l2 = s2.listMessages();
        check(l1.size() == 4 && l2.size() == 4, "expected 4 msgs");
        for (int i = 0; i < 4; i++) {
            check(LdJson.str(l1.get(i), "id", "").equals(LdJson.str(l2.get(i), "id", "")), "order mismatch at " + i);
        }
        // Expect bbb, ccc (lamport 5, tie by id), aaa (10), ddd (20)
        check("bbb".equals(LdJson.str(l1.get(0), "id", "")) && "ccc".equals(LdJson.str(l1.get(1), "id", ""))
                && "aaa".equals(LdJson.str(l1.get(2), "id", "")) && "ddd".equals(LdJson.str(l1.get(3), "id", "")), "lamport,id sort order wrong");
    }

    private static void tLamportAdvance(File d) {
        PeerStore st = new PeerStore(d, "nA");
        st.load();
        st.mergeBatch(Arrays.asList(textMsg("remote50", 50, "from fast clock")), null, null);
        Map<String, Object> local = new LinkedHashMap<String, Object>();
        local.put("type", "text"); local.put("content", "after 50");
        Map<String, Object> created = st.createLocalMessage(local);
        check(LdJson.lng(created, "lamport", 0) >= 51, "expected lamport >= 51 after observing 50, got " + created.get("lamport"));
        check(LdJson.str(created, "origin_id", "").equals("nA"), "origin_id should default to local nodeId");
    }

    private static void tBak(File d) throws Exception {
        File dir = new File(d, "store");
        PeerStore st = new PeerStore(dir, "nA");
        st.load();
        st.createLocalMessage(mapOf("type", "text", "content", "one"));
        st.createLocalMessage(mapOf("type", "text", "content", "two"));
        // Third save creates a verified .bak holding 2 messages (or latest)
        st.createLocalMessage(mapOf("type", "text", "content", "three"));
        File main = new File(dir, "history.json");
        File bak = new File(dir, "history.json.bak");
        check(bak.isFile() && NodeUtil.isValidJsonArrayFile(bak), "valid .bak missing after writes");
        int bakCount = LdJson.parseArr(NodeUtil.readUtf8(bak)).size();
        check(bakCount >= 2, "bak should contain recent snapshot, got " + bakCount);
        // Corrupt main -> load must fall back to .bak
        NodeUtil.writeUtf8Plain(main, "{corrupted json!!!");
        PeerStore rec = new PeerStore(dir, "nA");
        rec.load();
        check(rec.listMessages().size() >= 2, "fallback to bak failed, got " + rec.listMessages().size());
        // Corrupt both main and bak -> must throw and refuse to overwrite
        NodeUtil.writeUtf8Plain(main, "BROKEN");
        NodeUtil.writeUtf8Plain(bak, "ALSO BROKEN");
        boolean threw = false;
        try {
            PeerStore bad = new PeerStore(dir, "nA");
            bad.load();
        } catch (RuntimeException expected) {
            threw = true;
        }
        check(threw, "double corrupt history must throw instead of returning empty list");
        check("BROKEN".equals(NodeUtil.readUtf8(main)), "corrupt main must not be overwritten when both corrupt");
        check("ALSO BROKEN".equals(NodeUtil.readUtf8(bak)), "corrupt bak must not be overwritten");
    }

    private static void tMigration(File d) throws Exception {
        File dir = new File(d, "legacy");
        dir.mkdirs();
        List<Object> legacy = new ArrayList<Object>();
        List<String> origIds = new ArrayList<String>();
        for (int i = 0; i < 60; i++) {
            Map<String, Object> m = new LinkedHashMap<String, Object>();
            String id = String.format("legacy%029d", i);
            origIds.add(id);
            m.put("id", id);
            m.put("type", i % 2 == 0 ? "text" : "image");
            m.put("sender_id", "olduser");
            m.put("device_name", "旧电脑");
            m.put("content", "第" + i + "条");
            m.put("ts", 1690000000L + i);
            m.put("date", "2026-12-01");
            m.put("timestamp", "12:00");
            if (i % 2 == 1) { m.put("saved_name", "pic" + i + ".jpg"); m.put("filename", "pic" + i + ".jpg"); m.put("size", 12345L); }
            legacy.add(m);
        }
        File hf = new File(dir, "history.json");
        NodeUtil.writeUtf8Plain(hf, LdJson.stringify(legacy));
        PeerStore st = new PeerStore(dir, "winNode");
        st.load();
        List<Map<String, Object>> migrated = st.listMessages();
        check(migrated.size() == 60, "expected 60 migrated messages, got " + migrated.size());
        for (int i = 0; i < 60; i++) {
            check(st.getMessage(origIds.get(i)) != null, "lost original id " + origIds.get(i));
            Map<String, Object> m = st.getMessage(origIds.get(i));
            check(LdJson.lng(m, "lamport", 0) == (long) (i + 1), "lamport should be " + (i + 1) + " got " + m.get("lamport"));
            check(m.containsKey("origin_id") && m.containsKey("origin_seq") && m.containsKey("star_ts"), "missing migrated fields");
            if (i % 2 == 1) check(LdJson.str(m, "file_id", "").equals("pic" + i + ".jpg"), "legacy file_id should default to saved_name");
        }
        check(new File(dir, "history.json.bak").isFile(), ".bak snapshot should exist after migration");
        // Reload idempotence: no duplicate fields change or count change
        PeerStore again = new PeerStore(dir, "winNode");
        again.load();
        check(again.listMessages().size() == 60, "reload after migration changed count");
    }

    private static Map<String, Object> mapOf(Object... kv) {
        Map<String, Object> m = new LinkedHashMap<String, Object>();
        for (int i = 0; i + 1 < kv.length; i += 2) m.put(String.valueOf(kv[i]), kv[i + 1]);
        return m;
    }

    private static void deleteDir(File f) {
        if (f == null || !f.exists()) return;
        File[] kids = f.listFiles();
        if (kids != null) for (File k : kids) deleteDir(k);
        f.delete();
    }
}
