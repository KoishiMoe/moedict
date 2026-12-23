import java.io.BufferedReader;
import java.io.FileInputStream;
import java.io.InputStreamReader;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.util.Arrays;
import java.util.HashMap;

public class BulkCompiler {
    private static final String ENGINE_FACTORY_CLASS =
            "com.google.android.apps.inputmethod.libs.hmm.EngineFactory";
    private static final String ACCESSOR_CLASS =
            "com.google.android.apps.inputmethod.libs.hmm.MutableDictionaryAccessorImpl";
    private static final String ACCESSOR_ID =
            "zh_t_i0_pinyin_new_words_dictionary_accessor";
    private static final String DICT_NAME =
            "system_optional_dict_3_3";

    private static Object getEngineFactoryInstance(Class<?> efCls) throws Exception {
        Method preferred = null;
        for (Method m : efCls.getDeclaredMethods()) {
            if (Modifier.isStatic(m.getModifiers())
                    && m.getParameterTypes().length == 0
                    && m.getReturnType() == efCls) {
                if ("a".equals(m.getName())) {
                    preferred = m;
                    break;
                }
                if (preferred == null) {
                    preferred = m;
                }
            }
        }
        if (preferred == null) {
            throw new IllegalStateException("Cannot locate EngineFactory singleton getter");
        }
        preferred.setAccessible(true);
        return preferred.invoke(null);
    }

    private static long getEngineHandle(Class<?> efCls, Object efInstance) throws Exception {
        Field handleField = null;
        for (Field f : efCls.getDeclaredFields()) {
            if (!Modifier.isStatic(f.getModifiers()) && f.getType() == long.class) {
                if (handleField != null) {
                    throw new IllegalStateException("Multiple long fields found on EngineFactory");
                }
                handleField = f;
            }
        }
        if (handleField == null) {
            throw new IllegalStateException("Cannot locate native handle field on EngineFactory");
        }
        handleField.setAccessible(true);
        return handleField.getLong(efInstance);
    }

    private static String jsonEscape(String s) {
        if (s == null) {
            return "";
        }
        StringBuilder sb = new StringBuilder(s.length() + 16);
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '\\': sb.append("\\\\"); break;
                case '"': sb.append("\\\""); break;
                case '\b': sb.append("\\b"); break;
                case '\f': sb.append("\\f"); break;
                case '\n': sb.append("\\n"); break;
                case '\r': sb.append("\\r"); break;
                case '\t': sb.append("\\t"); break;
                default:
                    if (c < 0x20) {
                        sb.append(String.format("\\u%04x", (int) c));
                    } else {
                        sb.append(c);
                    }
            }
        }
        return sb.toString();
    }

    public static String compile(String tsvPath, String outPath, int freq, int tokenCat, int rawMaxLen) throws Exception {
        Class<?> efCls = Class.forName(ENGINE_FACTORY_CLASS);
        Object efInstance = getEngineFactoryInstance(efCls);
        if (efInstance == null) {
            return "{\"ok\":false,\"error\":\"ENGINE_FACTORY_NULL\"}";
        }
        long engineHandle = getEngineHandle(efCls, efInstance);
        if (engineHandle == 0) {
            return "{\"ok\":false,\"error\":\"ENGINE_HANDLE_ZERO\"}";
        }

        Method mCreateAcc = efCls.getDeclaredMethod(
                "nativeCreateMutableDictionaryAccessor",
                long.class, String.class, String.class, String.class);
        mCreateAcc.setAccessible(true);
        long handle = (Long) mCreateAcc.invoke(null, engineHandle, ACCESSOR_ID, "", DICT_NAME);
        if (handle == 0) {
            return "{\"ok\":false,\"error\":\"NEED_INIT_ZH_CN\"}";
        }

        Class<?> accCls = Class.forName(ACCESSOR_CLASS);
        Method mNew = accCls.getDeclaredMethod("nativeNewEmptyDictionary", long.class);
        Method mIns = accCls.getDeclaredMethod(
                "nativeInsertOrUpdate",
                long.class, String[].class, int[].class, String.class,
                int.class, boolean.class, boolean.class);
        Method mSize = accCls.getDeclaredMethod("nativeGetDictionarySize", long.class);
        Method mPersist = accCls.getDeclaredMethod("nativePersist", long.class, String.class);
        Method mClose = accCls.getDeclaredMethod("nativeClose", long.class);
        mNew.setAccessible(true);
        mIns.setAccessible(true);
        mSize.setAccessible(true);
        mPersist.setAccessible(true);
        mClose.setAccessible(true);

        try {
            long t0 = System.currentTimeMillis();
            boolean newOk = (Boolean) mNew.invoke(null, handle);
            HashMap<Integer, int[]> idCache = new HashMap<>();
            int[] zeroIds = new int[]{0};
            int inserted = 0;
            int failed = 0;
            int rawCount = 0;
            int segCount = 0;
            StringBuilder samples = new StringBuilder();

            try (BufferedReader br = new BufferedReader(
                    new InputStreamReader(new FileInputStream(tsvPath), "UTF-8"))) {
                String line;
                while ((line = br.readLine()) != null) {
                    int tab = line.indexOf('\t');
                    if (tab < 0) {
                        continue;
                    }
                    String word = line.substring(0, tab).trim();
                    String py = line.substring(tab + 1).trim();
                    if (word.isEmpty() || py.isEmpty()) {
                        continue;
                    }
                    String[] toks = py.split("\\s+");
                    boolean ok;
                    if (toks.length <= rawMaxLen) {
                        String joined = String.join("", toks);
                        ok = (Boolean) mIns.invoke(null, handle, new String[]{joined}, zeroIds, word, freq, false, true);
                        rawCount++;
                    } else {
                        int[] ids = idCache.get(toks.length);
                        if (ids == null) {
                            ids = new int[toks.length];
                            Arrays.fill(ids, tokenCat);
                            idCache.put(toks.length, ids);
                        }
                        ok = (Boolean) mIns.invoke(null, handle, toks, ids, word, freq, false, true);
                        segCount++;
                    }
                    if (ok) {
                        inserted++;
                    } else {
                        failed++;
                        if (failed <= 25) {
                            if (failed > 1) {
                                samples.append(',');
                            }
                            samples.append('"').append(jsonEscape(word + "=" + py)).append('"');
                        }
                        if (inserted == 0 && failed >= 20) {
                            return "{\"ok\":false,\"error\":\"NEED_INIT_ZH_CN\",\"failedSamples\":[" + samples + "]}";
                        }
                    }
                }
            }

            long t1 = System.currentTimeMillis();
            int dictSize = (Integer) mSize.invoke(null, handle);
            boolean persistOk = (Boolean) mPersist.invoke(null, handle, outPath);
            long t2 = System.currentTimeMillis();

            return "{"
                    + "\"ok\":" + (newOk && persistOk && inserted > 0)
                    + ",\"newOk\":" + newOk
                    + ",\"inserted\":" + inserted
                    + ",\"failed\":" + failed
                    + ",\"rawCount\":" + rawCount
                    + ",\"segCount\":" + segCount
                    + ",\"dictSize\":" + dictSize
                    + ",\"persistOk\":" + persistOk
                    + ",\"insertMs\":" + (t1 - t0)
                    + ",\"persistMs\":" + (t2 - t1)
                    + ",\"failedSamples\":[" + samples + "]"
                    + "}";
        } finally {
            mClose.invoke(null, handle);
        }
    }
}
