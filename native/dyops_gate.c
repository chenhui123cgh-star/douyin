/*
 * dyops_gate.dll —— 选择器解密、反调试与映像完整性自检。
 *
 * 为什么要有它（而不是留在 Python 里）：
 *   Python/Nuitka 产物的符号表是空的，VMProtect 在图形界面里根本选不到函数，
 *   上一版只能对 exe 做压缩，<Procedures /> 与 <Objects /> 都是空的，等于没加。
 *   这里把 VMProtect 的标记直接写在 C 源码里（VMProtectBeginUltra / VMProtectEnd），
 *   加壳时 VMP 按标记自动把这一段虚拟化，跟 Nuitka 是否保留符号无关，每次发版都生效。
 *
 * 为什么返回明文表而不是「通过/不通过」：
 *   判断型函数被改一条跳转就绕过去了。这里的返回值就是解密后的选择器表本身，
 *   破解者即使把校验改成恒真，也拿不到表——表只存在于这段被虚拟化的代码里。
 *
 * 为什么密钥内置在这个 DLL 里：
 *   上一个版本每次开工都要从远程变量取当期密钥，等于每周必须有人改一次后台，
 *   忘一次全员失灵。现在把未来 N 期的密钥种子直接编进 DLL（``period_keys.h``
 *   由 build_gate.py 生成），客户端只按本地时间算「第几期」。
 *   抓包拿不到任何密钥（服务端只下发一个期号数字），运维成本归零；
 *   以后换密钥随发版自动生效——重跑 build_selector_tables.py 再编译一次就是新的一批。
 *
 * 对外接口（ctypes 直接调）：
 *   int dyops_unseal(const char *blob_b64, int blob_len, const char *key_hex,
 *                    char **out_json, int *out_len);
 *       0 = 成功；1 = 参数错；2 = base64 坏；3 = 认证标签不匹配（密钥不对/密文被改）；
 *       4 = 输出缓冲失败；5 = 明文不是 JSON 对象；
 *       6 = 加解密子系统异常；7 = 检测到调试器（不吐明文）。
 *   int dyops_unseal_slot(const char *blob_b64, int blob_len, int slot,
 *                         char **out_json, int *out_len);
 *       同上的返回码，但密钥来自内置槽位（0..N-1 为期密钥，DYOPS_SLOT_REMOTE 为
 *       远程关键选择器专用槽）。密钥从头到尾不出这个函数。
 *   int dyops_slot_count(void);  内置期密钥个数
 *   void dyops_free(char *p);
 *   int dyops_selfcheck(const char *expect_text_sha256);
 *       位掩码：1 IsDebuggerPresent / 2 PEB.BeingDebugged / 4 远程调试器
 *               8 NtQueryInformationProcess(DebugPort) / 16 VMP 检测到调试器
 *               32 VMP 映像 CRC 不符 / 64 .text 段哈希与期望值不符
 *   int dyops_text_hash(char *out_hex, int cap);
 *       主程序 .text 段 SHA-256 的十六进制（64 字符 + NUL），0 表示成功。
 *   int dyops_version(void);
 *
 * 以下三个是 Kauth「VMP 授权锁」的对接口（配合 VMProtectBeginUltraLockByKey）：
 *   int dyops_hwid(char *out, int cap);
 *       取本机 VMP 硬件 ID（VMProtectGetCurrentHWID）。0 = 成功，非 0 = 失败。
 *       只有加壳时启用 Licensing（用后台上传的 .vmp 产品密钥）才返回有效值；
 *       未启用时返回失败，调用方据此跳过授权锁，登录完全不受影响。
 *   int dyops_set_serial(const char *serial);
 *       写入登录下发的 vmpSerial（VMProtectSetSerialNumber）。返回序列号状态位，
 *       0 = 正确。
 *   int dyops_serial_state(void);
 *       查询当前序列号状态位（VMProtectGetSerialNumberState）。
 */

#include <windows.h>
#include <bcrypt.h>
#include <string.h>

#include "VMProtectSDK.h"

/* period_keys.h 由 build_gate.py 在编译前生成（不随源码入库）：
 *   #define DYOPS_SLOT_COUNT 60
 *   static const unsigned char DYOPS_SLOTS[DYOPS_SLOT_COUNT + 1][32] = {...};
 * 最后一槽（索引 DYOPS_SLOT_COUNT）是远程关键选择器专用密钥。
 * 没有这个文件时退化成「只能按 hex 密钥解」，方便单独调试 C 模块。 */
#if defined(__has_include)
#  if __has_include("period_keys.h")
#    include "period_keys.h"
#    define DYOPS_SLOT_REMOTE DYOPS_SLOT_COUNT
#  endif
#endif
#ifndef DYOPS_SLOT_COUNT
#  define DYOPS_SLOT_COUNT 0
#  define DYOPS_SLOT_REMOTE 0
static const unsigned char DYOPS_SLOTS[1][32] = {{0}};
#endif

#ifndef NT_SUCCESS
#define NT_SUCCESS(x) (((NTSTATUS)(x)) >= 0)
#endif

#ifndef STATUS_AUTH_TAG_MISMATCH
#define STATUS_AUTH_TAG_MISMATCH ((NTSTATUS)0xC000A002L)
#endif

#define GCM_NONCE_LEN 12
#define GCM_TAG_LEN 16
#define AES_KEY_LEN 32
#define MAX_PLAIN (4 * 1024 * 1024)

/* --------------------------------------------------------------- 小工具 */

static void secure_zero(void *p, size_t n) {
    volatile unsigned char *q = (volatile unsigned char *)p;
    while (n--) {
        *q++ = 0;
    }
}

static int hex_val(int c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static int from_hex(const char *hex, size_t hex_len, unsigned char *out, size_t out_cap) {
    size_t i;
    if (hex_len % 2 || hex_len / 2 > out_cap) return -1;
    for (i = 0; i < hex_len; i += 2) {
        int hi = hex_val((unsigned char)hex[i]);
        int lo = hex_val((unsigned char)hex[i + 1]);
        if (hi < 0 || lo < 0) return -1;
        out[i / 2] = (unsigned char)((hi << 4) | lo);
    }
    return (int)(hex_len / 2);
}

static int b64_val(int c) {
    if (c >= 'A' && c <= 'Z') return c - 'A';
    if (c >= 'a' && c <= 'z') return c - 'a' + 26;
    if (c >= '0' && c <= '9') return c - '0' + 52;
    if (c == '+' || c == '-') return 62;
    if (c == '/' || c == '_') return 63;
    return -1;
}

/* 标准/URL 安全两种字母表都认，跳过空白与 '='。返回字节数，失败 -1。 */
static int from_base64(const char *src, int len, unsigned char *out, size_t out_cap) {
    unsigned int acc = 0;
    int bits = 0;
    size_t written = 0;
    int i;
    if (!src || len <= 0) return -1;
    for (i = 0; i < len; i++) {
        int v;
        unsigned char ch = (unsigned char)src[i];
        if (ch == ' ' || ch == '\n' || ch == '\r' || ch == '\t' || ch == '=') continue;
        v = b64_val(ch);
        if (v < 0) return -1;
        acc = (acc << 6) | (unsigned int)v;
        bits += 6;
        if (bits >= 8) {
            bits -= 8;
            if (written >= out_cap) return -1;
            out[written++] = (unsigned char)((acc >> bits) & 0xFF);
        }
    }
    return (int)written;
}

static int to_hex(const unsigned char *data, int len, char *out, int cap) {
    static const char *digits = "0123456789abcdef";
    int i;
    if (cap < len * 2 + 1) return -1;
    for (i = 0; i < len; i++) {
        out[i * 2] = digits[(data[i] >> 4) & 0x0F];
        out[i * 2 + 1] = digits[data[i] & 0x0F];
    }
    out[len * 2] = '\0';
    return 0;
}

static int sha256(const unsigned char *data, size_t len, unsigned char *out32) {
    BCRYPT_ALG_HANDLE alg = NULL;
    BCRYPT_HASH_HANDLE hash = NULL;
    unsigned char buf[32];
    DWORD got = 0;
    NTSTATUS st;
    int ok = -1;

    if (!NT_SUCCESS(BCryptOpenAlgorithmProvider(&alg, BCRYPT_SHA256_ALGORITHM, NULL, 0))) {
        return -1;
    }
    if (!NT_SUCCESS(BCryptCreateHash(alg, &hash, NULL, 0, NULL, 0, 0))) {
        BCryptCloseAlgorithmProvider(alg, 0);
        return -1;
    }
    if (NT_SUCCESS(BCryptHashData(hash, (PUCHAR)data, (ULONG)len, 0)) &&
        NT_SUCCESS(BCryptFinishHash(hash, buf, sizeof(buf), 0))) {
        memcpy(out32, buf, 32);
        ok = 0;
    }
    secure_zero(buf, sizeof(buf));
    BCryptDestroyHash(hash);
    BCryptCloseAlgorithmProvider(alg, 0);
    (void)got;
    return ok;
}

/* ------------------------------------------------------------- AES-GCM */

/*
 * 用 Windows CNG 解密：不进第三方库，编译产物干净。
 * 密钥派生与 Python 侧完全一致： SHA256(hex_decode(key_hex))。
 */
static int gcm_decrypt(const unsigned char *key32, const unsigned char *nonce,
                       const unsigned char *tag, const unsigned char *cipher,
                       int cipher_len, unsigned char *plain) {
    BCRYPT_ALG_HANDLE alg = NULL;
    BCRYPT_KEY_HANDLE key = NULL;
    BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO info;
    ULONG produced = 0;
    NTSTATUS st;
    int rc = 3;

    if (!NT_SUCCESS(BCryptOpenAlgorithmProvider(&alg, BCRYPT_AES_ALGORITHM, NULL, 0))) {
        return 6;
    }
    if (!NT_SUCCESS(BCryptSetProperty(alg, BCRYPT_CHAINING_MODE,
                                      (PUCHAR)BCRYPT_CHAIN_MODE_GCM,
                                      sizeof(BCRYPT_CHAIN_MODE_GCM), 0))) {
        BCryptCloseAlgorithmProvider(alg, 0);
        return 6;
    }
    if (!NT_SUCCESS(BCryptGenerateSymmetricKey(alg, &key, NULL, 0,
                                               (PUCHAR)key32, AES_KEY_LEN, 0))) {
        BCryptCloseAlgorithmProvider(alg, 0);
        return 6;
    }

    BCRYPT_INIT_AUTH_MODE_INFO(info);
    info.pbNonce = (PUCHAR)nonce;
    info.cbNonce = GCM_NONCE_LEN;
    info.pbTag = (PUCHAR)tag;
    info.cbTag = GCM_TAG_LEN;
    info.pbAuthData = NULL;
    info.cbAuthData = 0;

    st = BCryptDecrypt(key, (PUCHAR)cipher, (ULONG)cipher_len, &info, NULL, 0,
                       plain, (ULONG)cipher_len, &produced, 0);
    if (NT_SUCCESS(st)) {
        plain[produced] = '\0';
        rc = 0;
    } else if (st == STATUS_AUTH_TAG_MISMATCH) {
        rc = 3;
    } else {
        rc = 6;
    }

    BCryptDestroyKey(key);
    BCryptCloseAlgorithmProvider(alg, 0);
    return rc;
}

/* ------------------------------------------------------- 导出：解密入口 */

/*
 * 解密核心。密钥要么来自内置槽位（slot >= 0），要么来自调用方传的 hex
 * （slot < 0，仅调试/测试用）。整段包在 VMProtectBeginUltra 里，包括
 * 「从槽位取密钥 + 派生 + 解密 + 认证标签校验」，所以密钥从头到尾不出函数。
 */
static int unseal_core(const char *blob_b64, int blob_len,
                       const char *key_hex, int slot,
                       char **out_json, int *out_len) {
    unsigned char *raw = NULL;
    unsigned char *plain = NULL;
    unsigned char key_seed[64];
    unsigned char key32[AES_KEY_LEN];
    char *result = NULL;
    int raw_len = 0;
    int seed_len = 0;
    int cipher_len = 0;
    int rc = 1;

    if (!blob_b64 || blob_len <= 0 || !out_json || !out_len) {
        return 1;
    }
    if (slot < 0 && !key_hex) {
        return 1;
    }
    *out_json = NULL;
    *out_len = 0;

    VMProtectBeginUltra("dyops.unseal");

    /* 这段是真正的关键：密钥派生 + 解密 + 认证标签校验全在里面。
     * 加壳后整段变成虚拟机字节码，静态反汇编看不到也改不了。
     *
     * 调试器检测故意内联在这里，而不是调用外面的 selfcheck：
     * VMP 只虚拟化 Begin/End 之间的代码，调用外部函数那段不会被虚拟化，
     * 破解者 patch 掉那个函数就绕过了。内联之后想绕过只能改虚拟化字节码本身。
     * 只查误报率最低的三项，DebugPort 之类的留给独立自检，免得误伤正版用户。 */
    {
        int unsafe = 0;
        unsigned char *peb = NULL;
        if (IsDebuggerPresent()) {
            unsafe = 1;
        }
#if defined(__x86_64__) || defined(_M_X64)
        __asm__ __volatile__("movq %%gs:0x60, %0" : "=r"(peb));
#else
        __asm__ __volatile__("movl %%fs:0x30, %0" : "=r"(peb));
#endif
        if (peb && peb[2]) {
            unsafe = 1;
        }
        if (VMProtectIsProtected() && VMProtectIsDebuggerPresent(TRUE)) {
            unsafe = 1;
        }
        if (unsafe) {
            rc = 7; /* 环境不安全，不吐明文 */
            goto done;
        }
    }

    if (slot >= 0) {
        /* 内置槽：期密钥 0..N-1，DYOPS_SLOT_REMOTE 留给远程关键选择器。
         * N=0（没有密钥清单的临时编译）时只剩远程专用槽可用。 */
        if (slot > DYOPS_SLOT_REMOTE) {
            rc = 1;
            goto done;
        }
        if (sha256(DYOPS_SLOTS[slot], AES_KEY_LEN, key32) != 0) {
            rc = 6;
            goto done;
        }
    } else {
        seed_len = from_hex(key_hex, strlen(key_hex), key_seed, sizeof(key_seed));
        if (seed_len <= 0) {
            rc = 1;
            goto done;
        }
        /* 与 Python 的 hashlib.sha256(bytes.fromhex(text)).digest() 一致 */
        if (sha256(key_seed, (size_t)seed_len, key32) != 0) {
            rc = 6;
            goto done;
        }
    }

    raw = (unsigned char *)HeapAlloc(GetProcessHeap(), 0, (SIZE_T)blob_len + 4);
    if (!raw) {
        rc = 4;
        goto done;
    }
    raw_len = from_base64(blob_b64, blob_len, raw, (size_t)blob_len);
    if (raw_len < GCM_NONCE_LEN + GCM_TAG_LEN + 1) {
        rc = 2;
        goto done;
    }

    cipher_len = raw_len - GCM_NONCE_LEN - GCM_TAG_LEN;
    plain = (unsigned char *)HeapAlloc(GetProcessHeap(), 0, (SIZE_T)cipher_len + 8);
    if (!plain) {
        rc = 4;
        goto done;
    }

    rc = gcm_decrypt(key32, raw, raw + GCM_NONCE_LEN,
                     raw + GCM_NONCE_LEN + GCM_TAG_LEN, cipher_len, plain);
    if (rc != 0) {
        goto done;
    }

    /* 只接受 JSON 对象，防止塞别的东西进来 */
    if (plain[0] != '{') {
        rc = 5;
        goto done;
    }

    result = (char *)HeapAlloc(GetProcessHeap(), 0, (SIZE_T)cipher_len + 1);
    if (!result) {
        rc = 4;
        goto done;
    }
    memcpy(result, plain, (size_t)cipher_len);
    result[cipher_len] = '\0';
    *out_json = result;
    *out_len = cipher_len;
    result = NULL;
    rc = 0;

done:
    if (plain) {
        secure_zero(plain, (size_t)cipher_len + 1);
        HeapFree(GetProcessHeap(), 0, plain);
    }
    if (raw) {
        HeapFree(GetProcessHeap(), 0, raw);
    }
    if (result) {
        HeapFree(GetProcessHeap(), 0, result);
    }
    secure_zero(key_seed, sizeof(key_seed));
    secure_zero(key32, sizeof(key32));

    VMProtectEnd();
    return rc;
}

/* 按 hex 密钥解密（调试与测试用；线上走下面的槽位版本） */
__declspec(dllexport) int dyops_unseal(const char *blob_b64, int blob_len,
                                       const char *key_hex,
                                       char **out_json, int *out_len) {
    return unseal_core(blob_b64, blob_len, key_hex, -1, out_json, out_len);
}

/* 按内置槽位解密：密钥不出 DLL，抓包也拿不到 */
__declspec(dllexport) int dyops_unseal_slot(const char *blob_b64, int blob_len,
                                            int slot,
                                            char **out_json, int *out_len) {
    if (slot < 0) {
        return 1;
    }
    return unseal_core(blob_b64, blob_len, NULL, slot, out_json, out_len);
}

__declspec(dllexport) int dyops_slot_count(void) {
    return DYOPS_SLOT_COUNT;
}

__declspec(dllexport) void dyops_free(char *p) {
    if (p) {
        HeapFree(GetProcessHeap(), 0, p);
    }
}

/* --------------------------------------------------------- 映像自检 */

static int text_section(const unsigned char **out_data, SIZE_T *out_size) {
    unsigned char *base = (unsigned char *)GetModuleHandleW(NULL);
    IMAGE_DOS_HEADER *dos;
    IMAGE_NT_HEADERS *nt;
    IMAGE_SECTION_HEADER *sec;
    int i;

    if (!base) return -1;
    dos = (IMAGE_DOS_HEADER *)base;
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) return -1;
    nt = (IMAGE_NT_HEADERS *)(base + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE) return -1;

    sec = IMAGE_FIRST_SECTION(nt);
    for (i = 0; i < nt->FileHeader.NumberOfSections; i++, sec++) {
        if (memcmp(sec->Name, ".text", 5) == 0) {
            SIZE_T size = sec->Misc.VirtualSize ? sec->Misc.VirtualSize : sec->SizeOfRawData;
            *out_data = base + sec->VirtualAddress;
            *out_size = size;
            return 0;
        }
    }
    return -1;
}

__declspec(dllexport) int dyops_text_hash(char *out_hex, int cap);

/* 不带 VMP 标记的裸实现：给 selfcheck 内部复用，避免 Begin/End 嵌套。 */
static int text_hash_raw(char *out_hex, int cap) {
    const unsigned char *data = NULL;
    SIZE_T size = 0;
    unsigned char digest[32];
    if (!out_hex || cap < 65) return -1;
    if (text_section(&data, &size) != 0 || !data || size == 0) return -1;
    if (sha256(data, size, digest) != 0) return -1;
    return to_hex(digest, 32, out_hex, cap);
}

__declspec(dllexport) int dyops_text_hash(char *out_hex, int cap) {
    int rc = -1;
    if (!out_hex || cap < 65) return -1;
    VMProtectBeginUltra("dyops.texthash");
    rc = text_hash_raw(out_hex, cap);
    VMProtectEnd();
    return rc;
}

/* 判断「当前进程是不是被调试/被改过」。命中任意一项就返回非 0 位掩码。 */
__declspec(dllexport) int dyops_selfcheck(const char *expect_sha256) {
    int flags = 0;

    VMProtectBeginUltra("dyops.selfcheck");

    if (IsDebuggerPresent()) flags |= 1;

    /* 直接读 PEB.BeingDebugged：IsDebuggerPresent 被 hook 成恒 0 时这里仍然有效 */
    {
        unsigned char *peb = NULL;
#if defined(__x86_64__) || defined(_M_X64)
        __asm__ __volatile__("movq %%gs:0x60, %0" : "=r"(peb));
#else
        __asm__ __volatile__("movl %%fs:0x30, %0" : "=r"(peb));
#endif
        if (peb && peb[2]) flags |= 2;
    }

    {
        BOOL remote = FALSE;
        if (CheckRemoteDebuggerPresent(GetCurrentProcess(), &remote) && remote) {
            flags |= 4;
        }
    }

    /* ProcessDebugPort（ntdll 动态取，不静态导入，避免被当成可疑特征） */
    {
        typedef NTSTATUS(NTAPI * pfn_nqip)(HANDLE, ULONG, PVOID, ULONG, PULONG);
        HMODULE ntdll = GetModuleHandleW(L"ntdll.dll");
        if (ntdll) {
            pfn_nqip fn = (pfn_nqip)GetProcAddress(ntdll, "NtQueryInformationProcess");
            if (fn) {
                ULONG_PTR port = 0;
                if (fn(GetCurrentProcess(), 7 /* ProcessDebugPort */, &port,
                       sizeof(port), NULL) >= 0 && port != 0) {
                    flags |= 8;
                }
            }
        }
    }

    /* VMP 自带的检测：只有加壳后才真的有效，未加壳时返回 0，不影响开发 */
    if (VMProtectIsProtected()) {
        if (VMProtectIsDebuggerPresent(TRUE)) flags |= 16;
        if (!VMProtectIsValidImageCRC()) flags |= 32;
    }

    if (expect_sha256 && expect_sha256[0]) {
        char actual[80];
        if (text_hash_raw(actual, sizeof(actual)) == 0) {
            if (_stricmp(actual, expect_sha256) != 0) flags |= 64;
        } else {
            flags |= 64;
        }
    }

    VMProtectEnd();
    return flags;
}

__declspec(dllexport) int dyops_version(void) {
    return 1;
}

/* --------------------------------------------------- VMP 授权锁对接口 */

/*
 * 这三个函数故意不包 VMProtectBeginUltra：它们是授权 API 调用，不是关键算法。
 * 真正的「锁」要靠 VMProtectBeginUltraLockByKey 把解密那段包起来——没有有效
 * 序列号时那段代码不执行。
 *
 * 授权 API 用 GetProcAddress 动态取，而不是静态导入：静态导入会让 VMProtect
 * 在加壳时识别到授权调用、进而要求「授权参数已初始化」——而产品密钥文件
 * （.vmp）尚未就绪时这会直接导致加壳失败。动态取则在未启用 Licensing 时
 * 静默返回失败（取不到 VMProtectSDK64.dll），加壳照常，登录也不受影响。
 */
typedef int(__stdcall *fn_vmp_hwid)(char *, int);
typedef int(__stdcall *fn_vmp_set_serial)(const char *);
typedef int(__stdcall *fn_vmp_serial_state)(void);

static HMODULE vmp_sdk_module(void) {
    return GetModuleHandleW(L"VMProtectSDK64.dll");
}

__declspec(dllexport) int dyops_hwid(char *out, int cap) {
    if (!out || cap <= 0) {
        return -1;
    }
    out[0] = '\0';
    HMODULE m = vmp_sdk_module();
    if (!m) {
        return -1;
    }
    fn_vmp_hwid fn = (fn_vmp_hwid)(void *)GetProcAddress(m, "VMProtectGetCurrentHWID");
    if (!fn) {
        return -1;
    }
    return fn(out, cap);
}

__declspec(dllexport) int dyops_set_serial(const char *serial) {
    if (!serial || !serial[0]) {
        return -1;
    }
    HMODULE m = vmp_sdk_module();
    if (!m) {
        return -1;
    }
    fn_vmp_set_serial fn = (fn_vmp_set_serial)(void *)GetProcAddress(m, "VMProtectSetSerialNumber");
    if (!fn) {
        return -1;
    }
    return fn(serial);
}

__declspec(dllexport) int dyops_serial_state(void) {
    HMODULE m = vmp_sdk_module();
    if (!m) {
        return -1;
    }
    fn_vmp_serial_state fn = (fn_vmp_serial_state)(void *)GetProcAddress(m, "VMProtectGetSerialNumberState");
    if (!fn) {
        return -1;
    }
    return fn();
}

BOOL WINAPI DllMain(HINSTANCE inst, DWORD reason, LPVOID reserved) {
    (void)inst;
    (void)reason;
    (void)reserved;
    return TRUE;
}
