package com.filetransfer.node;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Minimal dependency-free JSON parser/serializer (pure Java 8, Android API 24+ safe).
 * Objects -> LinkedHashMap<String,Object>, arrays -> ArrayList<Object>,
 * integers -> Long, decimals -> Double, booleans -> Boolean, null -> null.
 */
public final class LdJson {
    private LdJson() {
    }

    public static Object parse(String s) {
        if (s == null) throw new IllegalArgumentException("null json");
        Parser p = new Parser(s);
        p.skipWs();
        Object v = p.readValue(0);
        p.skipWs();
        if (p.pos != p.s.length()) {
            throw new IllegalArgumentException("trailing characters at " + p.pos);
        }
        return v;
    }

    public static Map<String, Object> parseObj(String s) {
        Object o = parse(s);
        if (!(o instanceof Map)) throw new IllegalArgumentException("expected JSON object");
        @SuppressWarnings("unchecked")
        Map<String, Object> m = (Map<String, Object>) o;
        return m;
    }

    public static List<Object> parseArr(String s) {
        Object o = parse(s);
        if (!(o instanceof List)) throw new IllegalArgumentException("expected JSON array");
        @SuppressWarnings("unchecked")
        List<Object> a = (List<Object>) o;
        return a;
    }

    @SuppressWarnings("unchecked")
    public static Map<String, Object> asObj(Object o) {
        if (o instanceof Map) return (Map<String, Object>) o;
        return new LinkedHashMap<String, Object>();
    }

    @SuppressWarnings("unchecked")
    public static List<Object> asArr(Object o) {
        if (o instanceof List) return (List<Object>) o;
        return new ArrayList<Object>();
    }

    public static String str(Map<String, Object> m, String key, String def) {
        if (m == null) return def;
        Object v = m.get(key);
        return v instanceof String ? (String) v : (v == null ? def : String.valueOf(v));
    }

    public static long lng(Map<String, Object> m, String key, long def) {
        if (m == null) return def;
        Object v = m.get(key);
        if (v instanceof Number) return ((Number) v).longValue();
        if (v instanceof String) {
            try { return Long.parseLong(((String) v).trim()); } catch (Exception ignored) { }
        }
        return def;
    }

    public static boolean bool(Map<String, Object> m, String key, boolean def) {
        if (m == null) return def;
        Object v = m.get(key);
        if (v instanceof Boolean) return (Boolean) v;
        if (v instanceof Number) return ((Number) v).longValue() != 0;
        return def;
    }

    public static String stringify(Object o) {
        StringBuilder sb = new StringBuilder();
        writeVal(sb, o);
        return sb.toString();
    }

    private static void writeVal(StringBuilder sb, Object o) {
        if (o == null) {
            sb.append("null");
        } else if (o instanceof String) {
            writeStr(sb, (String) o);
        } else if (o instanceof Boolean) {
            sb.append(o);
        } else if (o instanceof Long || o instanceof Integer || o instanceof Short || o instanceof Byte) {
            sb.append(((Number) o).longValue());
        } else if (o instanceof Double || o instanceof Float) {
            double d = ((Number) o).doubleValue();
            if (Double.isNaN(d) || Double.isInfinite(d)) sb.append("0");
            else if (d == Math.floor(d) && Math.abs(d) < 9e15) sb.append((long) d);
            else sb.append(d);
        } else if (o instanceof Map) {
            sb.append('{');
            boolean first = true;
            for (Map.Entry<?, ?> e : ((Map<?, ?>) o).entrySet()) {
                if (!first) sb.append(',');
                first = false;
                writeStr(sb, String.valueOf(e.getKey()));
                sb.append(':');
                writeVal(sb, e.getValue());
            }
            sb.append('}');
        } else if (o instanceof Iterable) {
            sb.append('[');
            boolean first = true;
            for (Object item : (Iterable<?>) o) {
                if (!first) sb.append(',');
                first = false;
                writeVal(sb, item);
            }
            sb.append(']');
        } else {
            writeStr(sb, String.valueOf(o));
        }
    }

    private static void writeStr(StringBuilder sb, String s) {
        sb.append('"');
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"': sb.append("\\\""); break;
                case '\\': sb.append("\\\\"); break;
                case '\b': sb.append("\\b"); break;
                case '\f': sb.append("\\f"); break;
                case '\n': sb.append("\\n"); break;
                case '\r': sb.append("\\r"); break;
                case '\t': sb.append("\\t"); break;
                default:
                    if (c < 0x20 || c == 0x2028 || c == 0x2029) {
                        String hex = Integer.toHexString(c);
                        sb.append("\\u");
                        for (int k = hex.length(); k < 4; k++) sb.append('0');
                        sb.append(hex);
                    } else {
                        sb.append(c);
                    }
            }
        }
        sb.append('"');
    }

    private static final class Parser {
        final String s;
        int pos;

        Parser(String s) {
            this.s = s;
        }

        void skipWs() {
            while (pos < s.length()) {
                char c = s.charAt(pos);
                if (c == ' ' || c == '\t' || c == '\n' || c == '\r') pos++;
                else break;
            }
        }

        Object readValue(int depth) {
            if (depth > 200) throw new IllegalArgumentException("json nesting too deep");
            skipWs();
            if (pos >= s.length()) throw new IllegalArgumentException("unexpected end of json");
            char c = s.charAt(pos);
            if (c == '{') return readObj(depth + 1);
            if (c == '[') return readArr(depth + 1);
            if (c == '"') return readStr();
            if (c == 't') { expect("true"); return Boolean.TRUE; }
            if (c == 'f') { expect("false"); return Boolean.FALSE; }
            if (c == 'n') { expect("null"); return null; }
            if (c == '-' || (c >= '0' && c <= '9')) return readNum();
            throw new IllegalArgumentException("unexpected char '" + c + "' at " + pos);
        }

        void expect(String word) {
            if (!s.startsWith(word, pos)) throw new IllegalArgumentException("expected " + word + " at " + pos);
            pos += word.length();
        }

        Map<String, Object> readObj(int depth) {
            pos++; // {
            LinkedHashMap<String, Object> m = new LinkedHashMap<String, Object>();
            skipWs();
            if (pos < s.length() && s.charAt(pos) == '}') { pos++; return m; }
            while (true) {
                skipWs();
                if (pos >= s.length() || s.charAt(pos) != '"') throw new IllegalArgumentException("expected string key at " + pos);
                String k = readStr();
                skipWs();
                if (pos >= s.length() || s.charAt(pos) != ':') throw new IllegalArgumentException("expected ':' at " + pos);
                pos++;
                Object v = readValue(depth);
                m.put(k, v);
                skipWs();
                if (pos >= s.length()) throw new IllegalArgumentException("unclosed object");
                char c = s.charAt(pos++);
                if (c == '}') return m;
                if (c != ',') throw new IllegalArgumentException("expected ',' or '}' at " + (pos - 1));
            }
        }

        List<Object> readArr(int depth) {
            pos++; // [
            ArrayList<Object> list = new ArrayList<Object>();
            skipWs();
            if (pos < s.length() && s.charAt(pos) == ']') { pos++; return list; }
            while (true) {
                list.add(readValue(depth));
                skipWs();
                if (pos >= s.length()) throw new IllegalArgumentException("unclosed array");
                char c = s.charAt(pos++);
                if (c == ']') return list;
                if (c != ',') throw new IllegalArgumentException("expected ',' or ']' at " + (pos - 1));
            }
        }

        String readStr() {
            pos++; // opening "
            StringBuilder sb = new StringBuilder();
            while (pos < s.length()) {
                char c = s.charAt(pos++);
                if (c == '"') return sb.toString();
                if (c < 0x20) throw new IllegalArgumentException("raw control char in string");
                if (c == '\\') {
                    if (pos >= s.length()) throw new IllegalArgumentException("unclosed escape");
                    char e = s.charAt(pos++);
                    switch (e) {
                        case '"': sb.append('"'); break;
                        case '\\': sb.append('\\'); break;
                        case '/': sb.append('/'); break;
                        case 'b': sb.append('\b'); break;
                        case 'f': sb.append('\f'); break;
                        case 'n': sb.append('\n'); break;
                        case 'r': sb.append('\r'); break;
                        case 't': sb.append('\t'); break;
                        case 'u':
                            if (pos + 4 > s.length()) throw new IllegalArgumentException("short unicode escape");
                            int code = 0;
                            for (int i = 0; i < 4; i++) {
                                int d = Character.digit(s.charAt(pos++), 16);
                                if (d < 0) throw new IllegalArgumentException("bad unicode hex");
                                code = (code << 4) | d;
                            }
                            sb.append((char) code);
                            break;
                        default: throw new IllegalArgumentException("bad escape \\" + e);
                    }
                } else {
                    sb.append(c);
                }
            }
            throw new IllegalArgumentException("unclosed string");
        }

        Object readNum() {
            int start = pos;
            if (s.charAt(pos) == '-') pos++;
            if (pos >= s.length()) throw new IllegalArgumentException("incomplete number");
            if (s.charAt(pos) == '0') {
                pos++;
            } else if (s.charAt(pos) >= '1' && s.charAt(pos) <= '9') {
                while (pos < s.length() && Character.isDigit(s.charAt(pos))) pos++;
            } else {
                throw new IllegalArgumentException("bad number at " + start);
            }
            boolean isDouble = false;
            if (pos < s.length() && s.charAt(pos) == '.') {
                isDouble = true;
                pos++;
                int dStart = pos;
                while (pos < s.length() && Character.isDigit(s.charAt(pos))) pos++;
                if (pos == dStart) throw new IllegalArgumentException("digits required after decimal point");
            }
            if (pos < s.length() && (s.charAt(pos) == 'e' || s.charAt(pos) == 'E')) {
                isDouble = true;
                pos++;
                if (pos < s.length() && (s.charAt(pos) == '+' || s.charAt(pos) == '-')) pos++;
                int eStart = pos;
                while (pos < s.length() && Character.isDigit(s.charAt(pos))) pos++;
                if (pos == eStart) throw new IllegalArgumentException("digits required in exponent");
            }
            String token = s.substring(start, pos);
            try {
                if (!isDouble) return Long.valueOf(Long.parseLong(token));
                return Double.valueOf(Double.parseDouble(token));
            } catch (NumberFormatException e) {
                try {
                    return Double.valueOf(Double.parseDouble(token));
                } catch (Exception ex) {
                    throw new IllegalArgumentException("bad number " + token);
                }
            }
        }
    }
}
