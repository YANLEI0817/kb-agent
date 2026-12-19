package com.enterprise.kb.gateway.service;

import com.enterprise.kb.gateway.cache.QaCache;
import com.enterprise.kb.gateway.cache.QaCache.CacheKeyUtil;
import com.enterprise.kb.gateway.cache.QaCache.CachedAnswer;
import com.enterprise.kb.gateway.client.AgentClient;
import com.enterprise.kb.gateway.common.ApiTypes;
import com.enterprise.kb.gateway.common.ApiTypes.ApiException;
import com.enterprise.kb.gateway.common.ApiTypes.ErrorCode;
import com.enterprise.kb.gateway.config.GatewayProperties;
import com.enterprise.kb.gateway.degradation.LocalFallbackService;
import com.enterprise.kb.gateway.dto.ChatDtos.ChatDonePayload;
import com.enterprise.kb.gateway.dto.ChatDtos.ChatEvent;
import com.enterprise.kb.gateway.dto.ChatDtos.ChatRequest;
import com.enterprise.kb.gateway.dto.ChatDtos.CitationView;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicReference;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.MDC;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Service;
import org.springframework.http.codec.ServerSentEvent;
import reactor.core.publisher.Flux;
import reactor.core.publisher.Mono;

/**
 * I1 编排核心：校验 → 缓存 → 中继/降级 → 回写缓存。
 *
 * <p>Python 的 result 事件在此翻译为对外 done，并补 cacheHit/truncated/clamped。
 */
@Service
public class ChatService {

    private static final Logger LOG = LoggerFactory.getLogger(ChatService.class);

    private final QaCache cache;
    private final AgentClient agentClient;
    private final LocalFallbackService fallback;
    private final GatewayProperties properties;
    private final ObjectMapper objectMapper;

    public ChatService(QaCache cache,
                       AgentClient agentClient,
                       LocalFallbackService fallback,
                       GatewayProperties properties,
                       ObjectMapper objectMapper) {
        this.cache = cache;
        this.agentClient = agentClient;
        this.fallback = fallback;
        this.properties = properties;
        this.objectMapper = objectMapper;
    }

    public Flux<ServerSentEvent> chat(ChatRequest request, String sessionId, String requestId) {
        long started = System.nanoTime();
        String question = request.question();
        if (question == null || question.isBlank()) {
            return Flux.error(new ApiException(ErrorCode.INVALID_PARAM, "question 不能为空"));
        }
        if (question.chars().anyMatch(c -> c < 32 && c != '\n' && c != '\r' && c != '\t')) {
            return Flux.error(new ApiException(ErrorCode.INVALID_PARAM, "question 含非法控制字符"));
        }
        String effectiveSession = sessionId == null || sessionId.isBlank()
                ? ApiTypes.newSessionId() : sessionId;
        if (!ApiTypes.SESSION_ID_PATTERN.matcher(effectiveSession).matches()) {
            return Flux.error(new ApiException(ErrorCode.INVALID_PARAM, "sessionId 格式不合法"));
        }
        boolean truncated = question.length() > ApiTypes.MAX_QUESTION_CHARS;
        String downstreamQuestion = truncated
                ? question.substring(0, ApiTypes.MAX_QUESTION_CHARS) : question;
        int requestedTopK = request.topK() == null ? ApiTypes.DEFAULT_TOP_K : request.topK();
        int topK = Math.max(ApiTypes.MIN_TOP_K, Math.min(ApiTypes.MAX_TOP_K, requestedTopK));
        boolean clamped = topK != requestedTopK;
        String key = CacheKeyUtil.key(question, topK);
        ChatRequest downstream = ChatRequest.of(downstreamQuestion, effectiveSession, topK);

        return Flux.defer(() -> {
            MDC.put("requestId", requestId);
            MDC.put("sessionId", effectiveSession);
            MDC.put("mode", properties.getMode());
            return cache.scopedKey(key).onErrorReturn("")
                    .flatMapMany(scoped -> {
                        if (scoped.isEmpty()) {
                            return fromPython(downstream, question, scoped, requestId, truncated, clamped);
                        }
                        return cache.get(scoped)
                                .onErrorReturn(Optional.empty())
                                .flatMapMany(cached -> cached.isPresent()
                                        ? fromCache(cached.get(), requestId, truncated, clamped)
                                        : fromPython(downstream, question, scoped, requestId, truncated, clamped));
                    });
        }).doFinally(signal -> {
            double latencyMs = (System.nanoTime() - started) / 1_000_000.0;
            MDC.put("latencyMs", String.format("%.2f", latencyMs));
            LOG.info("api.chat.stream.done requestId={} sessionId={}", requestId, effectiveSession);
            MDC.clear();
        });
    }

    /** 缓存命中：token* → citation* → done(cacheHit=true)，从缓存引用明细重建事件（U2）。 */
    private Flux<ServerSentEvent> fromCache(
            CachedAnswer cached, String requestId, boolean truncated, boolean clamped) {
        List<CitationView> citations = cached.citations() == null ? List.of() : cached.citations();
        List<String> ids = cached.citationIds() == null || cached.citationIds().isEmpty()
                ? citations.stream().map(CitationView::citationId).toList()
                : cached.citationIds();
        ChatDonePayload payload = new ChatDonePayload(
                cached.answer(), ids, "retrieve", false, true, truncated, clamped, requestId);
        return Flux.concat(
                        Flux.fromIterable(splitTokens(cached.answer())).map(ChatEvent::token),
                        Flux.fromIterable(citations).map(view -> ChatEvent.citation(
                                view.citationId(), view.text(), view.source(), view.locator())),
                        Mono.just(ChatEvent.done(payload)))
                .doOnSubscribe(ignored -> MDC.put("cacheHit", "true"))
                .map(event -> toSse(event, null));
    }

    /** 缓存未命中：逐事件中继 Python SSE，异常走本地降级，绝不返回 500。 */
    private Flux<ServerSentEvent> fromPython(
            ChatRequest downstream,
            String originalQuestion,
            String cacheKey,
            String requestId,
            boolean truncated,
            boolean clamped) {
        StringBuilder answer = new StringBuilder();
        List<CitationView> citations = new ArrayList<>();
        AtomicReference<ChatDonePayload> donePayload = new AtomicReference<>();

        return agentClient.streamChat(downstream, requestId)
                .doOnNext(event -> {
                    switch (event.event() == null ? "" : event.event()) {
                        case "token" -> {
                            if (event.delta() != null) {
                                answer.append(event.delta());
                            }
                        }
                        case "citation" -> citations.add(CitationView.from(event));
                        case "result", "done" -> {
                            List<String> ids = event.citationIds() == null || event.citationIds().isEmpty()
                                    ? citations.stream().map(CitationView::citationId).toList()
                                    : event.citationIds();
                            ChatDonePayload payload = new ChatDonePayload(
                                    event.answer() == null ? answer.toString() : event.answer(),
                                    ids,
                                    event.route() == null ? "retrieve" : event.route(),
                                    event.degraded(),
                                    false,
                                    truncated,
                                    clamped,
                                    requestId == null ? event.agentCallId() : requestId);
                            donePayload.set(payload);
                            CachedAnswer cached = new CachedAnswer(
                                    payload.answer(), payload.citationIds(), citations, payload);
                            // 降级/无引用的回答不入缓存：知识库还是空的时候命中一次，
                            // 会把「未命中相关段落」固化在缓存里，后续补文档也查不出来。
                            boolean cacheable = !cacheKey.isEmpty() && !payload.degraded()
                                    && payload.citationIds() != null
                                    && !payload.citationIds().isEmpty();
                            if (cacheable) {
                                cache.put(cacheKey, cached)
                                        .onErrorResume(exception -> Mono.empty())
                                        .subscribe();
                            }
                        }
                        default -> {
                            // token/citation/result/done/error 之外的事件忽略
                        }
                    }
                })
                .onErrorResume(throwable -> {
                    String code = codeOf(throwable);
                    LOG.warn("agent.downstream.error code={} requestId={}", code, requestId);
                    MDC.put("degraded", "true");
                    MDC.put("errorCode", code);
                    return fallback.fallbackEvents(
                            originalQuestion, code, requestId, truncated, clamped);
                })
                .map(event -> toSse(event, donePayload.get()));
    }

    /** ChatEvent -> 对外 SSE（event + JSON data），result 翻译为 done。 */
    private ServerSentEvent toSse(ChatEvent event, ChatDonePayload override) {
        String name = event.event();
        if ("result".equals(name)) {
            name = "done";
        }
        Object data;
        switch (name) {
            case "token" -> data = Map.of("delta", event.delta() == null ? "" : event.delta());
            case "citation" -> {
                Map<String, Object> citation = new LinkedHashMap<>();
                citation.put("citationId", event.citationId());
                citation.put("text", event.text());
                citation.put("source", event.source());
                citation.put("locator", event.locator() == null ? Map.of() : event.locator());
                data = citation;
            }
            case "done" -> {
                // Python 的 result 用 Java 侧校验结果覆盖 truncated/clamped/cacheHit；
                // 直接来自 fallback/cache 的 done 事件保持自身载荷。
                data = "result".equals(event.event()) && override != null
                        ? override : payloadFrom(event);
            }
            case "error" -> data = Map.of(
                    "code", event.code() == null ? ErrorCode.INTERNAL.value() : event.code(),
                    "message", event.message() == null ? "知识库服务异常" : event.message());
            default -> data = Map.of("delta", event.delta() == null ? "" : event.delta());
        }
        try {
            return ServerSentEvent.builder(objectMapper.writeValueAsString(data))
                    .event(name)
                    .build();
        } catch (Exception exception) {
            return ServerSentEvent.builder("{}").event(name).build();
        }
    }

    private static ChatDonePayload payloadFrom(ChatEvent event) {
        return new ChatDonePayload(
                event.answer(),
                event.citationIds() == null ? List.of() : event.citationIds(),
                event.route() == null ? "retrieve" : event.route(),
                event.degraded(),
                event.cacheHit(),
                event.truncated(),
                event.clamped(),
                event.agentCallId());
    }

    private static String codeOf(Throwable throwable) {
        if (throwable instanceof ApiException apiException) {
            return apiException.getErrorCode().value();
        }
        if (throwable instanceof TimeoutException) {
            return ErrorCode.TIMEOUT.value();
        }
        return ErrorCode.DEP_UNAVAILABLE.value();
    }

    private static List<String> splitTokens(String text) {
        List<String> tokens = new ArrayList<>();
        String value = text == null ? "" : text;
        for (int index = 0; index < value.length(); index += 12) {
            tokens.add(value.substring(index, Math.min(index + 12, value.length())));
        }
        return tokens.isEmpty() ? List.of(value) : tokens;
    }
}
