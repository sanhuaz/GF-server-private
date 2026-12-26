package com.gfserver.phone;

import android.content.Context;
import android.content.res.AssetManager;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.Iterator;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TreeSet;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/**
 * 把 APK 内置的 server.zip 解到外部专属目录（首次启动一次）。
 * 8 GB 的资源包不在这里——它由 adb 推到 files/gfserver/data/cdn/android3060。
 *
 * 就绪判定 = gfserver.py 存在 + 解包完成标记存在。gfserver.py 在 server.zip 的
 * 721 个条目里排得很靠前（第 5 个），只看它的话，解包刚开始约 1 秒标记就成立，
 * 之后 160MB 解包期间进程被杀会留下永久残缺的树。所以：unzip 全部成功后才写
 * 完成标记；缺标记就重解——解包是逐条目覆盖写，对残缺树重解一次即收敛完整。
 * （旧版本装过且已完整解包的设备，升级后会重解一次，属一次性成本。）
 *
 * 代码与数据分离：server.zip 里带着 content/player 等玩家数据，重解会覆盖存档，
 * 所以既不能每次启动都重解，也让老设备在升级 APK 后拿不到新 .py。APK 另外内置
 * server-code.zip：ensureCode() 按 sha256 判断版本，不同才解到同级临时目录，
 * 再只把 *.py 与 CODE_EXTRA 白名单文件逐个搬进 dir（含 15 个 canonical 资源包
 * 与两份证书，用于设备 android3060 按清单精确名供应、覆盖安装自愈 TLS 证书）。
 * 玩家数据一个字节都不会被碰。
 * 2026-12-17 自愈修复：资源卷 res-v1 解压可能把 CODE_EXTRA 覆盖回旧字节，
 * ensureCode() 每次启动都会（与版本是否变化无关）按 code-extra-index.json 校验
 * 并从 server-code.zip 原子修复不一致项，同时清理旧卷残留的旧名文件。
 */
final class Payload {

    static final String ASSET = "server.zip";
    static final String CODE_ASSET = "server-code.zip";
    static final String INDEX_ASSET = "code-extra-index.json";
    static final String MARK = "gfserver.py";

    /**
     * 2026-12-17 自愈修复：旧资源卷 res-v1 里残留的旧名资源包。
     * 客户端按 190301 清单只认 b8cda06c...asset_textlpatch.ab，这个旧名文件
     * 只会在解压旧卷时被带回，任何启动/修复路径发现它都应删除。
     */
    private static final String LEGACY_TEXTLPATCH_REL =
            "data/cdn/android3060/00a0cd67eb68e1fd3818369331bf65adassettextlpatch.ab";

    /**
     * 代码包里允许随包覆盖的非 .py 文件（相对 gfserver 根）。
     * 热更清单原本只在 server.zip 首次解压时落地，之后不会再更新；
     * 放进代码包，才能靠 sha256 版本判定把新清单送到已装机。
     * daily_enabled.json 是灰域数据层开关（2026-11-27 新增）：旧 APK 解压的树里
     * 没有它，覆盖安装时随 code 包补上，避免旧设备升级后灰域被禁用。
     * 2026-12-19 资源更新修复（清单 190307）：对本次变化的 7 个 bundle，同时
     * 下发 exact（hashString+assetBundleName+".ab"）与 resname+".ab" 两种
     * canonical 文件名，全部写入新版字节，覆盖存量 res-v1 的旧文件。textlpatch
     * 的 exact 与 resname 同名；不再写旧版 LEGACY_TEXTLPATCH_REL（会被本类清理）。
     * texttable 字节未变，但保留其 exact+resname 两项。5 份只读目录 JSON 也随
     * code 包更新，覆盖升级无需重装 APK。
     * 2026-12-19 覆盖安装自愈（12-18 遗留）：旧版 ensureCode 只搬 *.py 与当时的
     * CODE_EXTRA，覆盖安装后设备上仍是旧 server.crt（或缺失），launcher 的 TLS
     * 证书与客户端信任锚对不上，客户端表现为「无法获取服务器列表」。因此把
     * certs/server.crt + certs/server.key 纳入白名单，由 repairExtrasIfNeeded
     * 在每次启动按索引校验并原子修复（Files.move 子目录自动创建，既有逻辑生效）。
     * 共 24 项（7 个数据文件 + 15 个 AB + 2 份证书）。
     * 必须与 android-server/tools/make_assets.py 的 CODE_EXTRA 逐项一致。
     */
    private static final java.util.Set<String> CODE_EXTRA =
            new java.util.HashSet<>(java.util.Arrays.asList(
                    "data/cdn/ResConfigLocal",
                    "data/daily_enabled.json",
                    "content/banner.json",
                    "data/events_catalog.json",
                    "data/login_backgrounds.json",
                    "data/procurement_banners.json",
                    "data/procurement_themes.json",
                    "certs/server.crt",
                    "certs/server.key",
                    "data/cdn/android3060/1709853a05f7ba67748d33211dcf3fd3asset_particlesother.ab",
                    "data/cdn/android3060/f9cdb7d85d80eb73511a5463fc4a047easset_shader.ab",
                    "data/cdn/android3060/20db563a706326505d5ef56d5d3c0005asset_textes.ab",
                    "data/cdn/android3060/b8cda06cd1530368cc826d447442e1f7cd67f4f6asset_textlpatch.ab",
                    "data/cdn/android3060/7e2f43c11be5882912e64c4708df74aeasset_texttable.ab",
                    "data/cdn/android3060/c0040daac9716d977ae787990ca5eec7resource_avglanguage.ab",
                    "data/cdn/android3060/b0b3b4781bb5b20607a11ce6b7732d2eresource_spine.ab",
                    "data/cdn/android3060/f573ca5d002ab86cc7907d991d4f3a8ccharacter_commander.ab",
                    "data/cdn/android3060/xG7RvJaXDJwoSNSPxTRlI1niSup30SJTsCCnVXKJxmo0AzkbVUxPAAVopjJ1Swassetparticlesother.ab",
                    "data/cdn/android3060/DAprl1hjnOZg5GkP4B0VZNleIjc5Ur3fhTqSe8NFYWpx25Yfc3MeC3ozKKQDnassetshader.ab",
                    "data/cdn/android3060/n3DwTHXKA1NFuHRR2XRwoTanMewuNYk8DwMNHx8QnQXdjKYrbu3CgZBrCG8auassettextes.ab",
                    "data/cdn/android3060/vgbqBEDeRefsdsP5lS85QcobUPQLJ4Qt8qtrMEKHT4xJoK93fuAUFLKuNtSyTP4resourceavglanguage.ab",
                    "data/cdn/android3060/G7iqZDXwSgeXBnYLU7pbqZtNoOVx31ka9mAr4vJ1V3K0iGSLviKpPwNyJbVRyassettexttable.ab",
                    "data/cdn/android3060/IeCFN684l2BHOO6X7kBvTSpbTIVE79DtzAkfLYf27N8eMQ9IMkoLUjANdZuH7aVresourcespine.ab",
                    "data/cdn/android3060/MpM51TlAsb8g242hlZMcm9fbsd9BItX4KLvi2yyL0zaVLarnUm8Mqlv4qJgzDAltcharactercommander.ab"));

    // 仅保留本机热补丁对应的两项。证书、Python、其他 CODE_EXTRA 始终按 APK 更新。
    private static boolean keepLocal(File dir, String rel) {
        if (!rel.equals("data/cdn/ResConfigLocal") &&
                !rel.equals("data/cdn/android3060/b8cda06cd1530368cc826d447442e1f7cd67f4f6asset_textlpatch.ab")) {
            return false;
        }
        File file = new File(dir, rel);
        return new File(dir, ".keep-local-resources").isFile() && file.isFile() && file.length() > 0;
    }

    private Payload() {
    }

    /** 与 gfserver 树同级的配套文件（标记、临时目录），不污染服务端目录。 */
    private static File sideFile(File dir, String suffix) {
        File parent = dir.getParentFile();
        File base = parent == null ? dir : parent;
        return new File(base, dir.getName() + suffix);
    }

    /** 解包完成标记：放在 gfserver 树外面，不给 Python 服务端添它不认识的文件。 */
    private static File okMark(File dir) {
        return sideFile(dir, ".unzip-ok");
    }

    /** 代码包版本标记：内容是 server-code.zip 的 sha256。 */
    private static File codeMark(File dir) {
        return sideFile(dir, ".code-ok");
    }

    /** code-extra-index.json 中单条 CODE_EXTRA 的期望大小与 sha256。 */
    private static final class IndexEntry {
        final long size;
        final String sha256;

        IndexEntry(long size, String sha256) {
            this.size = size;
            this.sha256 = sha256;
        }
    }

    static boolean ready(File dir) {
        return new File(dir, MARK).isFile() && okMark(dir).isFile();
    }

    static void ensure(Context ctx, File dir) throws IOException {
        if (ready(dir)) {
            AppLog.i("服务端文件已就位，跳过解包");
            return;
        }
        AssetManager am = ctx.getAssets();
        InputStream raw;
        try {
            raw = am.open(ASSET);
        } catch (IOException e) {
            throw new IOException("APK 里没有 assets/" + ASSET + "，这个包不完整", e);
        }
        if (!dir.exists() && !dir.mkdirs()) {
            throw new IOException("建不了目录 " + dir);
        }
        AppLog.i("解包到 " + dir + "（首次启动，或上次解包未完成）");
        unzip(raw, dir);
        if (!okMark(dir).createNewFile()) {
            throw new IOException("写不了解包完成标记 " + okMark(dir));
        }
        if (!ready(dir)) {
            throw new IOException("解包后仍找不到 " + MARK);
        }
    }

    /**
     * 升级服务端 *.py 代码与 CODE_EXTRA 白名单文件，并自愈资源包，不碰其他数据文件。
     *
     * 必须由 ServerService 在 ensure() 之后单独调用：ensure() 在 ready() 为真时
     * 提前 return，老设备升级后走的正是那条路径，代码包不能被那个 return 挡掉。
     * 本方法幂等，可重复调用。
     *
     * 版本判定 = assets 里 server-code.zip 的 sha256 与 gfserver.code-ok 的内容比较。
     * 不同才解包：先解到 &lt;dir&gt;.code.tmp/，再把其中每个 *.py 及 CODE_EXTRA 白名单
     * 文件用 Files.move(REPLACE_EXISTING) 搬到 dir 对应路径（子目录自动创建），
     * 全部成功后才写标记。
     * 2026-12-17 自愈修复：sha 相同（代码已是新版）时也不能直接 return —— 管理台
     * 解压旧资源卷 res-v1 后会把 3 个同名 CODE_EXTRA 覆盖回旧字节并带回旧名
     * 00a0cd...assettextlpatch.ab，若不校验就会永久卡在客户端反复重下。现在无论
     * sha 是否变化，最后都会执行 repairExtrasIfNeeded()：按 APK 内
     * code-extra-index.json 校验 24 项 CODE_EXTRA，不一致/缺失就从 server-code.zip
     * 原子重写，并清理旧名残留。
     * 失败清理临时目录并抛 IOException；现有文件最多被覆盖一部分，不会出现
     * 半截文件（Files.move 是同一卷内的原子 rename，不是边读边写目标文件）。
     */
    static void ensureCode(Context ctx, File dir) throws IOException {
        if (!dir.exists() && !dir.mkdirs()) {
            throw new IOException("建不了目录 " + dir);
        }
        AssetManager am = ctx.getAssets();
        String sha;
        InputStream in = null;
        try {
            in = am.open(CODE_ASSET);
            sha = sha256(in);
        } catch (IOException e) {
            throw new IOException("APK 里没有 assets/" + CODE_ASSET + "，这个包不完整", e);
        } finally {
            closeQuietly(in);
        }

        File mark = codeMark(dir);
        String old = "";
        if (mark.isFile()) {
            try {
                old = readText(mark).trim();
            } catch (IOException e) {
                // 标记读不了就当没写过，走更新流程；否则一台坏标记的机器永远升不了级
                AppLog.e("读不了代码版本标记，按需要更新处理：" + mark + " " + e);
            }
        }
        if (mark.isFile() && sha.equals(old)) {
            // 2026-12-17：这里不能提前 return，必须继续执行资源包校验/修复与旧名清理。
            AppLog.i("服务端代码已是新版（" + sha.substring(0, 12) + "...），校验资源包");
        } else {
            File parent = dir.getParentFile();
            if (parent == null) {
                throw new IOException("定位不到 " + dir + " 的父目录，无法创建代码临时目录");
            }
            final File tmp = new File(parent, dir.getName() + ".code.tmp");
            deleteTree(tmp);
            AppLog.i("更新服务端代码：" + sha.substring(0, 12) + "...");
            try {
                InputStream raw = am.open(CODE_ASSET);
                try {
                    unzip(raw, tmp);   // 复用既有的 zip-slip 拦截
                } finally {
                    closeQuietly(raw);
                }
                int moved = movePy(tmp, tmp, dir);
                writeMark(mark, sha);
                AppLog.i("代码包已更新：" + moved + " 个文件（*.py + CODE_EXTRA），标记 "
                        + mark.getName());
            } catch (IOException e) {
                deleteTree(tmp);
                throw e;
            } catch (RuntimeException e) {
                deleteTree(tmp);
                throw e;
            }
            deleteTree(tmp);
        }
        // 除显式保留的两项本地资源外，设备上的 CODE_EXTRA 必须与代码包一致，
        // 旧资源卷残留的旧名文件也必须清理干净。
        repairExtrasIfNeeded(ctx, dir);
    }

    /** 读取 APK 内 code-extra-index.json，校验并返回 CODE_EXTRA 的期望值表。 */
    private static Map<String, IndexEntry> readIndex(AssetManager am) throws IOException {
        InputStream in = null;
        try {
            in = am.open(INDEX_ASSET);
            ByteArrayOutputStream bos = new ByteArrayOutputStream();
            byte[] buf = new byte[16 * 1024];
            int n;
            while ((n = in.read(buf)) > 0) {
                bos.write(buf, 0, n);
            }
            String text = new String(bos.toByteArray(), StandardCharsets.UTF_8);
            JSONObject root = new JSONObject(text);
            JSONObject entries = root.optJSONObject("entries");
            if (entries == null) {
                throw new IOException("索引缺少 entries 对象");
            }
            Map<String, IndexEntry> map = new HashMap<>();
            Iterator<String> keys = entries.keys();
            while (keys.hasNext()) {
                String rel = keys.next();
                JSONObject o = entries.optJSONObject(rel);
                if (o == null) {
                    throw new IOException("索引条目格式错误：" + rel);
                }
                long size = o.optLong("size", -1L);
                String sha = o.optString("sha256", "").toLowerCase(Locale.US);
                if (size < 0 || !isSha256Hex(sha)) {
                    throw new IOException("索引条目字段非法：" + rel);
                }
                map.put(rel, new IndexEntry(size, sha));
            }
            for (String rel : CODE_EXTRA) {
                if (!map.containsKey(rel)) {
                    throw new IOException("索引缺少 CODE_EXTRA 条目：" + rel);
                }
            }
            return map;
        } catch (JSONException e) {
            throw new IOException("解析 " + INDEX_ASSET + " 失败：" + e.getMessage(), e);
        } finally {
            closeQuietly(in);
        }
    }

    private static boolean isSha256Hex(String s) {
        if (s == null || s.length() != 64) {
            return false;
        }
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            boolean ok = (c >= '0' && c <= '9')
                    || (c >= 'a' && c <= 'f')
                    || (c >= 'A' && c <= 'F');
            if (!ok) {
                return false;
            }
        }
        return true;
    }

    private static String sha256File(File f) throws IOException {
        try (InputStream in = new BufferedInputStream(new FileInputStream(f))) {
            return sha256(in);
        }
    }

    private static boolean matches(File dir, String rel, IndexEntry expect) {
        if (!CODE_EXTRA.contains(rel) || rel.contains("..")) {
            return false;
        }
        File f = new File(dir, rel);
        if (!f.isFile() || f.length() != expect.size) {
            return false;
        }
        try {
            return expect.sha256.equalsIgnoreCase(sha256File(f));
        } catch (IOException e) {
            AppLog.e("校验资源包失败 " + rel + "：" + e);
            return false;
        }
    }

    /** 删除旧资源卷残留的旧名文件；不碰正常资源与别名文件。 */
    private static boolean cleanupLegacyResidue(File dir) {
        if (!dir.exists() || !dir.isDirectory()) {
            return false;
        }
        File legacy = new File(dir, LEGACY_TEXTLPATCH_REL);
        if (!legacy.exists()) {
            return false;
        }
        if (legacy.isFile() && legacy.delete()) {
            AppLog.i("已清理旧资源卷残留文件：" + LEGACY_TEXTLPATCH_REL);
            return true;
        }
        AppLog.e("旧资源卷残留文件清理失败：" + legacy);
        return false;
    }

    /**
     * 2026-12-17 自愈修复：校验设备上 24 项 CODE_EXTRA 与 APK 内代码包字节一致，
     * 不一致/缺失的条目从 server-code.zip 解到 &lt;dir&gt;.code.tmp 后原子搬回，
     * 并清理旧资源卷残留的旧名文件。返回修复摘要，失败项记 AppLog.e 后继续其余项。
     * 索引读取失败时回退为全量重写 CODE_EXTRA（并对照代码包字节重校），不静默跳过。
     * 2026-12-19：CODE_EXTRA 扩到 24 项（新增 certs/server.crt、certs/server.key），
     * 覆盖安装后旧证书会被这里按索引替换回代码包字节。
     */
    static String repairExtrasIfNeeded(Context ctx, File dir) throws IOException {
        if (!dir.exists() && !dir.mkdirs()) {
            throw new IOException("建不了目录 " + dir);
        }
        cleanupLegacyResidue(dir);
        AssetManager am = ctx.getAssets();

        Map<String, IndexEntry> index = null;
        try {
            index = readIndex(am);
        } catch (IOException e) {
            AppLog.e("读取 " + INDEX_ASSET + " 失败，回退全量重写 CODE_EXTRA：" + e);
        }

        List<String> bad = new ArrayList<>();
        if (index != null) {
            for (String rel : new TreeSet<>(CODE_EXTRA)) {
                if (!matches(dir, rel, index.get(rel))) {
                    bad.add(rel);
                }
            }
            if (bad.isEmpty()) {
                String msg = "资源包校验通过：" + CODE_EXTRA.size() + " 项与代码包一致";
                AppLog.i(msg);
                return msg;
            }
        } else {
            bad.addAll(new TreeSet<>(CODE_EXTRA));
        }

        // 索引读取失败时也只排除本地补丁，证书仍需修复并复验。
        for (Iterator<String> it = bad.iterator(); it.hasNext();) {
            String rel = it.next();
            if (keepLocal(dir, rel)) {
                AppLog.i("保留本地热补丁：" + rel);
                it.remove();
            }
        }
        if (bad.isEmpty()) return "已保留本地热补丁，其他项与代码包一致";

        File parent = dir.getParentFile();
        if (parent == null) {
            throw new IOException("定位不到 " + dir + " 的父目录，无法创建修复临时目录");
        }
        File tmp = new File(parent, dir.getName() + ".code.tmp");
        deleteTree(tmp);
        AppLog.i("开始修复资源包：" + bad.size() + " 项不一致或缺失");
        int fixed = 0;
        int failed = 0;
        Map<String, IndexEntry> expected = new HashMap<>();
        try {
            InputStream raw;
            try {
                raw = am.open(CODE_ASSET);
            } catch (IOException e) {
                throw new IOException("APK 里没有 assets/" + CODE_ASSET + "，无法修复资源包", e);
            }
            try {
                unzip(raw, tmp);   // 复用既有的 zip-slip 拦截
            } finally {
                closeQuietly(raw);
            }
            for (String rel : bad) {
                try {
                    if (!CODE_EXTRA.contains(rel) || rel.contains("..")) {
                        throw new IOException("非法 CODE_EXTRA 条目：" + rel);
                    }
                    File src = new File(tmp, rel);
                    if (!src.isFile()) {
                        throw new IOException("代码包内缺少条目 " + rel);
                    }
                    if (index == null) {
                        expected.put(rel, new IndexEntry(src.length(), sha256File(src)));
                    }
                    File dst = new File(dir, rel);
                    File outParent = dst.getParentFile();
                    if (outParent != null && !outParent.exists() && !outParent.mkdirs()) {
                        throw new IOException("建不了目录 " + outParent);
                    }
                    Files.move(src.toPath(), dst.toPath(),
                            StandardCopyOption.REPLACE_EXISTING);
                    fixed++;
                } catch (IOException | RuntimeException e) {
                    failed++;
                    AppLog.e("修复资源包条目失败 " + rel + "：" + e);
                }
            }
        } finally {
            deleteTree(tmp);
        }

        // 修复后重校一次
        int remaining = 0;
        for (String rel : bad) {
            IndexEntry expect = index != null ? index.get(rel) : expected.get(rel);
            if (expect == null || !matches(dir, rel, expect)) {
                remaining++;
                AppLog.e("修复后仍不一致：" + rel);
            }
        }
        String msg = "资源包校验修复：修复 " + fixed + " 项，失败 " + failed
                + " 项，重校仍异常 " + remaining + " 项";
        AppLog.i(msg);
        if (remaining > 0) {
            throw new IOException(msg);
        }
        return msg;
    }

    /**
     * 把 tmp 树里的 *.py 与 CODE_EXTRA 白名单文件搬到 dir 对应位置，返回搬动数。
     * 只认 *.py 与 CODE_EXTRA：.pyc、其他数据文件都留在 tmp 里，随后整个删掉。
     */
    private static int movePy(File node, File root, File dir) throws IOException {
        File[] kids = node.listFiles();
        if (kids == null) {
            return 0;
        }
        final String prefix = root.getPath() + File.separator;
        int moved = 0;
        for (File f : kids) {
            if (f.isDirectory()) {
                moved += movePy(f, root, dir);
                continue;
            }
            String rel = f.getPath().substring(prefix.length());
            String relNorm = rel.replace('\\', '/');
            if (!f.getName().endsWith(".py") && !CODE_EXTRA.contains(relNorm)) {
                continue;
            }
            if (keepLocal(dir, relNorm)) continue;
            File out = new File(dir, rel);
            File outParent = out.getParentFile();
            if (outParent != null && !outParent.exists() && !outParent.mkdirs()) {
                throw new IOException("建不了目录 " + outParent);
            }
            Files.move(f.toPath(), out.toPath(), StandardCopyOption.REPLACE_EXISTING);
            moved++;
        }
        return moved;
    }

    /** 先写 .tmp 再 rename，避免进程被杀留下半截标记。 */
    private static void writeMark(File mark, String sha) throws IOException {
        File tmp = new File(mark.getPath() + ".tmp");
        try (OutputStream os = new FileOutputStream(tmp)) {
            os.write(sha.getBytes(StandardCharsets.US_ASCII));
        }
        try {
            Files.move(tmp.toPath(), mark.toPath(), StandardCopyOption.REPLACE_EXISTING);
        } catch (IOException e) {
            //noinspection ResultOfMethodCallIgnored
            tmp.delete();
            throw e;
        }
    }

    private static String readText(File f) throws IOException {
        try (InputStream in = new FileInputStream(f)) {
            ByteArrayOutputStream bos = new ByteArrayOutputStream();
            byte[] buf = new byte[1024];
            int n;
            while ((n = in.read(buf)) > 0) {
                bos.write(buf, 0, n);
            }
            return new String(bos.toByteArray(), StandardCharsets.US_ASCII);
        }
    }

    private static void closeQuietly(InputStream in) {
        if (in != null) {
            try {
                in.close();
            } catch (IOException ignored) {
                // 关流失败不影响解包结果
            }
        }
    }

    /** 流式计算 sha256，不把几 MB 的 zip 整个读进内存。 */
    private static String sha256(InputStream in) throws IOException {
        MessageDigest md;
        try {
            md = MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException e) {
            throw new IOException("本机没有 SHA-256 实现", e);
        }
        byte[] buf = new byte[64 * 1024];
        int n;
        while ((n = in.read(buf)) > 0) {
            md.update(buf, 0, n);
        }
        byte[] d = md.digest();
        StringBuilder sb = new StringBuilder(d.length * 2);
        for (byte b : d) {
            sb.append(Character.forDigit((b >> 4) & 0xF, 16));
            sb.append(Character.forDigit(b & 0xF, 16));
        }
        return sb.toString();
    }

    private static void deleteTree(File f) {
        if (f == null || !f.exists()) {
            return;
        }
        File[] kids = f.listFiles();
        if (kids != null) {
            for (File k : kids) {
                deleteTree(k);
            }
        }
        //noinspection ResultOfMethodCallIgnored
        f.delete();
    }

    /**
     * 把 zip 流解到 dir，返回解出的文件数。assets 解包与存档导入共用。
     * 调用方负责关闭 in（这里只在 try-with-resources 里包一层 ZipInputStream）。
     * 每个条目都会做 canonicalPath 越界检查：导入包是不可信输入，
     * 条目名带 ../ 或绝对路径时必须在解压阶段就拦下，不能落盘后才管。
     */
    static int unzip(InputStream in, File dir) throws IOException {
        if (!dir.exists() && !dir.mkdirs()) {
            throw new IOException("建不了目录 " + dir);
        }
        final String base = dir.getCanonicalPath() + File.separator;
        int files = 0;
        long bytes = 0;
        try (ZipInputStream zin = new ZipInputStream(new BufferedInputStream(in))) {
            ZipEntry e;
            byte[] buf = new byte[64 * 1024];
            while ((e = zin.getNextEntry()) != null) {
                File out = new File(dir, e.getName());
                if (!out.getCanonicalPath().startsWith(base)) {
                    throw new IOException("zip 条目越界，拒绝解出：" + e.getName());
                }
                if (e.isDirectory()) {
                    //noinspection ResultOfMethodCallIgnored
                    out.mkdirs();
                    continue;
                }
                if (keepLocal(dir, out.getCanonicalPath().substring(base.length()).replace(File.separatorChar, '/'))) {
                    continue;
                }
                File parent = out.getParentFile();
                if (parent != null && !parent.exists()) {
                    //noinspection ResultOfMethodCallIgnored
                    parent.mkdirs();
                }
                try (OutputStream os = new FileOutputStream(out)) {
                    int n;
                    while ((n = zin.read(buf)) > 0) {
                        os.write(buf, 0, n);
                        bytes += n;
                    }
                }
                files++;
                if (files % 500 == 0) {
                    AppLog.i("已解 " + files + " 个文件 / " + (bytes >> 20) + " MB");
                }
            }
        }
        AppLog.i("解包完成：" + files + " 个文件，" + (bytes >> 20) + " MB");
        return files;
    }
}
