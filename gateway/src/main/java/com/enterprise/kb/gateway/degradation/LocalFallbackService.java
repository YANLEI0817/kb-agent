package com.enterprise.kb.gateway.degradation;

import com.enterprise.kb.gateway.client.AgentClient;
import com.enterprise.kb.gateway.dto.ChatDtos.ChatDonePayload;
import com.enterprise.kb.gateway.dto.ChatDtos.ChatEvent;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;
import reactor.core.publisher.Flux;
import reactor.core.publisher.Mono;

/** Python 不可用时的确定性兜底（A6/U1）：逐 token 事件 + done(degraded=true)。 */
@Service
public class LocalFallbackService {

    private static final Logger LOG = LoggerFactory.getLogger(LocalFallbackService.class);
    private static final long PROBE_TTL_MS = 3000L;

    private final AgentClient agentClient;
    private final AtomicLong lastProbeMs = new AtomicLong(0L);
    private final AtomicBoolean lastReachable = new AtomicBoolean(false);

    public LocalFallbackService(AgentClient agentClient) {
        this.agentClient = agentClient;
    }

    /** 生成降级 SSE 事件序列：token* → done(degraded=true, citationIds=[])。 */
    public Flux<ChatEvent> fallbackEvents(
            String question, String code, String requestId, boolean truncated, boolean clamped) {
        String safeQuestion = question == null ? "" : question;
        String answer = "知识库服务暂不可用，当前为本地降级回答。您的问题：" + safeQuestion
                + "。请稍后重试，或联系知识库管理员确认服务状态。";
        List<String> tokens = splitTokens(answer);
        return Flux.fromIterable(tokens)
                .map(ChatEvent::token)
                .concatWith(Mono.just(ChatEvent.done(new ChatDonePayload(
                        answer,
                        List.of(),
                        "retrieve",
                        true,
                        false,
                        truncated,
                        clamped,
                        requestId))))
                .doOnSubscribe(ignored -> LOG.warn(
                        "agent.fallback degraded=true errorCode={} requestId={}", code, requestId));
    }

    /** 简化重载（无截断/钳制标记）。 */
    public Flux<ChatEvent> fallbackEvents(String question, String code, String requestId) {
        return fallbackEvents(question, code, requestId, false, false);
    }

    /** Python 可达性（带 3 秒缓存），用于 /actuator/health details。 */
    public Mono<Boolean> reachable() {
        long now = System.currentTimeMillis();
        if (now - lastProbeMs.get() < PROBE_TTL_MS && lastProbeMs.get() > 0) {
            return Mono.just(lastReachable.get());
        }
        return agentClient.health("req_health_" + Long.toHexString(now))
                .timeout(Duration.ofMillis(700))
                .map(view -> true)
                .onErrorReturn(false)
                .doOnNext(value -> {
                    lastReachable.set(value);
                    lastProbeMs.set(System.currentTimeMillis());
                });
    }

    /** 同步可达性（供诊断接口使用）。 */
    public boolean isReachable() {
        Boolean value = reachable().block(Duration.ofMillis(800));
        return Boolean.TRUE.equals(value);
    }

    private static List<String> splitTokens(String text) {
        List<String> tokens = new ArrayList<>();
        int size = 10;
        for (int start = 0; start < text.length(); start += size) {
            tokens.add(text.substring(start, Math.min(start + size, text.length())));
        }
        if (tokens.isEmpty()) {
            tokens.add(text);
        }
        return tokens;
    }
}
