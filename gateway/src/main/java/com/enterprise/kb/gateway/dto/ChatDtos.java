package com.enterprise.kb.gateway.dto;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import java.util.List;
import java.util.Map;

/** I1 流式问答相关 DTO（字段与 Python ChatRequest / SSE data 对齐）。 */
public final class ChatDtos {

    private ChatDtos() {
    }

    /** Java 对外及 Java→Python 的请求体；Python ChatRequest 仅接受这三个字段。 */
    @JsonIgnoreProperties(ignoreUnknown = true)
    public record ChatRequest(String question, String sessionId, Integer topK) {

        public static ChatRequest of(String question, String sessionId, int topK) {
            return new ChatRequest(question, sessionId, topK);
        }
    }

    /** SSE 事件的统一内部表示；event ∈ {token,citation,result,done,error}。 */
    @JsonIgnoreProperties(ignoreUnknown = true)
    public record ChatEvent(
            String event,
            String delta,
            String citationId,
            String text,
            String source,
            Map<String, Object> locator,
            String answer,
            List<String> citationIds,
            String route,
            boolean degraded,
            boolean cacheHit,
            boolean truncated,
            boolean clamped,
            String agentCallId,
            String code,
            String message) {

        public static ChatEvent token(String delta) {
            return new ChatEvent("token", delta, null, null, null, null, null, null,
                    null, false, false, false, false, null, null, null);
        }

        public static ChatEvent citation(String id, String text, String source, Map<String, Object> locator) {
            return new ChatEvent("citation", null, id, text, source, locator, null, null,
                    null, false, false, false, false, null, null, null);
        }

        public static ChatEvent done(ChatDonePayload payload) {
            return new ChatEvent("done", null, null, null, null, null, payload.answer(),
                    payload.citationIds(), payload.route(), payload.degraded(), payload.cacheHit(),
                    payload.truncated(), payload.clamped(), payload.agentCallId(), null, null);
        }

        public static ChatEvent error(String code, String message) {
            return new ChatEvent("error", null, null, null, null, null, null, null,
                    null, false, false, false, false, null, code, message);
        }
    }

    /** done 事件载荷（DESIGN §3.2）。 */
    @JsonIgnoreProperties(ignoreUnknown = true)
    public record ChatDonePayload(
            String answer,
            List<String> citationIds,
            String route,
            boolean degraded,
            boolean cacheHit,
            boolean truncated,
            boolean clamped,
            String agentCallId) {
        @com.fasterxml.jackson.annotation.JsonProperty("noHits")
        public boolean noHits() {
            return degraded && "retrieve".equals(route) && (citationIds == null || citationIds.isEmpty());
        }
    }

    /** 缓存中保存的引用详情，用于命中时重建 citation 事件（决策 U2）。 */
    @JsonIgnoreProperties(ignoreUnknown = true)
    public record CitationView(
            String citationId,
            String text,
            String source,
            Map<String, Object> locator) {

        public static CitationView from(ChatEvent event) {
            return new CitationView(event.citationId(), event.text(), event.source(), event.locator());
        }
    }
}
