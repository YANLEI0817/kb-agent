package com.enterprise.kb.gateway.cache;

import com.enterprise.kb.gateway.dto.ChatDtos.ChatDonePayload;
import com.enterprise.kb.gateway.dto.ChatDtos.CitationView;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.text.Normalizer;
import java.util.HexFormat;
import java.util.List;
import java.util.Locale;
import reactor.core.publisher.Mono;

/** 缓存端口与键生成工具（DESIGN 决策 A8 / §7.5）。 */
public interface QaCache {

    /** 问答开始时固定版本，入库前的慢请求只能回写旧版本。 */
    Mono<String> scopedKey(String key);

    Mono<Void> advanceVersion();

    Mono<java.util.Optional<CachedAnswer>> get(String key);

    Mono<Void> put(String key, CachedAnswer value);

    /** 缓存体：完整答案 + 引用明细 + 标记（U2 用于重建 citation 事件）。 */
    record CachedAnswer(
            String answer,
            List<String> citationIds,
            List<CitationView> citations,
            ChatDonePayload payload) {
    }

    /** 归一化 + SHA-256 缓存键；与 Python normalize_question/cache_key 语义一致。 */
    final class CacheKeyUtil {

        /** Python string.punctuation + 中文标点（与 app/core/models.py 相同集合）。 */
        private static final String PUNCTUATION =
                "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
                        + "，。！？、；：（）【】《》“”‘’…—～·「」〈〉｛｝％＃＆＊＋－／＼";

        private CacheKeyUtil() {
        }

        /** NFKC + lower + 去标点 + 去空白。 */
        public static String normalize(String question) {
            String value = question == null ? "" : question;
            String normalized = Normalizer.normalize(value, Normalizer.Form.NFKC)
                    .toLowerCase(Locale.ROOT);
            StringBuilder builder = new StringBuilder(normalized.length());
            normalized.codePoints()
                    .filter(codePoint -> !Character.isWhitespace(codePoint))
                    .filter(codePoint -> PUNCTUATION.indexOf(codePoint) < 0)
                    .forEach(builder::appendCodePoint);
            return builder.toString();
        }

        /** qa:{sha256(normalized + '|' + topK)}。 */
        public static String key(String question, int topK) {
            String raw = normalize(question) + "|" + topK;
            try {
                byte[] digest = MessageDigest.getInstance("SHA-256")
                        .digest(raw.getBytes(StandardCharsets.UTF_8));
                return "qa:" + HexFormat.of().formatHex(digest);
            } catch (Exception exception) {
                throw new IllegalStateException("SHA-256 不可用", exception);
            }
        }
    }
}
