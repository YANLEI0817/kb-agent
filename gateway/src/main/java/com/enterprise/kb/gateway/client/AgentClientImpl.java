package com.enterprise.kb.gateway.client;

import com.enterprise.kb.gateway.common.ApiTypes;
import com.enterprise.kb.gateway.common.ApiTypes.ApiException;
import com.enterprise.kb.gateway.common.ApiTypes.ApiResponse;
import com.enterprise.kb.gateway.common.ApiTypes.ErrorCode;
import com.enterprise.kb.gateway.config.GatewayProperties;
import com.enterprise.kb.gateway.dto.AgentDtos.AgentInvokeRequest;
import com.enterprise.kb.gateway.dto.AgentDtos.AgentInvokeResponse;
import com.enterprise.kb.gateway.dto.AgentDtos.HealthView;
import com.enterprise.kb.gateway.dto.ChatDtos.ChatEvent;
import com.enterprise.kb.gateway.dto.ChatDtos.ChatRequest;
import com.enterprise.kb.gateway.dto.DocumentDtos.ChunkResponse;
import com.enterprise.kb.gateway.dto.DocumentDtos.DocListResponse;
import com.enterprise.kb.gateway.dto.DocumentDtos.IngestRequest;
import com.enterprise.kb.gateway.dto.DocumentDtos.IngestResponse;
import com.enterprise.kb.gateway.dto.DocumentDtos.RetrieveRequest;
import com.enterprise.kb.gateway.dto.DocumentDtos.RetrieveResponse;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.github.resilience4j.circuitbreaker.CircuitBreaker;
import io.github.resilience4j.reactor.circuitbreaker.operator.CircuitBreakerOperator;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;
import org.springframework.core.ParameterizedTypeReference;
import org.springframework.core.io.ByteArrayResource;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatusCode;
import org.springframework.http.MediaType;
import org.springframework.http.client.MultipartBodyBuilder;
import org.springframework.stereotype.Component;
import org.springframework.web.reactive.function.BodyInserters;
import org.springframework.web.reactive.function.client.ClientResponse;
import org.springframework.web.reactive.function.client.WebClient;
import org.springframework.http.codec.ServerSentEvent;
import org.springframework.web.util.UriUtils;
import reactor.core.publisher.Flux;
import reactor.core.publisher.Mono;

/**
 * WebClient 实现：注入 X-Internal-Token / X-Request-Id，SSE 逐事件中继，
 * 使用 Resilience4j CircuitBreaker 保护所有跨服务调用。
 */
@Component
public class AgentClientImpl implements AgentClient {

    private final WebClient webClient;
    private final ObjectMapper objectMapper;
    private final CircuitBreaker circuitBreaker;
    private final String baseUrl;

    public AgentClientImpl(WebClient agentWebClient,
                           ObjectMapper objectMapper,
                           CircuitBreaker kbAgentCircuitBreaker,
                           GatewayProperties properties) {
        this.webClient = agentWebClient;
        this.objectMapper = objectMapper;
        this.circuitBreaker = kbAgentCircuitBreaker;
        this.baseUrl = properties.getAgent().getBaseUrl().replaceAll("/+$", "");
    }

    @Override
    public Flux<ChatEvent> streamChat(ChatRequest request, String requestId) {
        return webClient.post()
                .uri("/internal/chat/stream")
                .header(ApiTypes.HEADER_REQUEST_ID, requestId)
                .contentType(MediaType.APPLICATION_JSON)
                .accept(MediaType.TEXT_EVENT_STREAM)
                .bodyValue(request)
                .retrieve()
                .onStatus(HttpStatusCode::isError, this::mapError)
                .bodyToFlux(new ParameterizedTypeReference<ServerSentEvent<String>>() { })
                .transformDeferred(CircuitBreakerOperator.of(circuitBreaker))
                .map(this::toChatEvent);
    }

    @Override
    public Mono<IngestResponse> ingest(IngestRequest request, String requestId) {
        return postJson(
                "/internal/ingest",
                request,
                requestId,
                new ParameterizedTypeReference<ApiResponse<IngestResponse>>() { })
                .flatMap(this::unwrap);
    }

    @Override
    public Mono<IngestResponse> ingestFile(
            String docId, String filename, byte[] content, Map<String, String> meta, String requestId) {
        MultipartBodyBuilder builder = new MultipartBodyBuilder();
        builder.part("file", new ByteArrayResource(content) {
            @Override
            public String getFilename() {
                return filename;
            }
        });
        if (docId != null && !docId.isBlank()) {
            builder.part("docId", docId);
        }
        if (meta != null) {
            if (meta.containsKey("title")) {
                builder.part("title", meta.get("title"));
            }
            if (meta.containsKey("source")) {
                builder.part("source", meta.get("source"));
            }
        }
        return webClient.post()
                .uri("/internal/ingest")
                .header(ApiTypes.HEADER_REQUEST_ID, requestId)
                .contentType(MediaType.MULTIPART_FORM_DATA)
                .body(BodyInserters.fromMultipartData(builder.build()))
                .retrieve()
                .onStatus(HttpStatusCode::isError, this::mapError)
                .bodyToMono(new ParameterizedTypeReference<ApiResponse<IngestResponse>>() { })
                .transformDeferred(CircuitBreakerOperator.of(circuitBreaker))
                .flatMap(this::unwrap);
    }

    @Override
    public Mono<RetrieveResponse> retrieve(RetrieveRequest request, String requestId) {
        return webClient.post()
                .uri("/internal/retrieve")
                .header(ApiTypes.HEADER_REQUEST_ID, requestId)
                .contentType(MediaType.APPLICATION_JSON)
                .bodyValue(request)
                .retrieve()
                .onStatus(HttpStatusCode::isError, this::mapError)
                .bodyToMono(new ParameterizedTypeReference<ApiResponse<RetrieveResponse>>() { })
                .transformDeferred(CircuitBreakerOperator.of(circuitBreaker))
                .flatMap(this::unwrap);
    }

    @Override
    public Mono<ChunkResponse> chunk(String docId, String chunkId, String requestId) {
        String encodedDoc = UriUtils.encodePathSegment(docId, StandardCharsets.UTF_8);
        String encodedChunk = UriUtils.encodePathSegment(chunkId, StandardCharsets.UTF_8);
        URI uri = URI.create(baseUrl + "/internal/docs/" + encodedDoc + "/chunks/" + encodedChunk);
        return webClient.get()
                .uri(uri)
                .header(ApiTypes.HEADER_REQUEST_ID, requestId)
                .retrieve()
                .onStatus(HttpStatusCode::isError, this::mapError)
                .bodyToMono(new ParameterizedTypeReference<ApiResponse<ChunkResponse>>() { })
                .transformDeferred(CircuitBreakerOperator.of(circuitBreaker))
                .flatMap(this::unwrap);
    }

    @Override
    public Mono<AgentInvokeResponse> invoke(AgentInvokeRequest request, String requestId) {
        return webClient.post()
                .uri("/internal/agent/invoke")
                .header(ApiTypes.HEADER_REQUEST_ID, requestId)
                .contentType(MediaType.APPLICATION_JSON)
                .bodyValue(request)
                .retrieve()
                .onStatus(HttpStatusCode::isError, this::mapError)
                .bodyToMono(new ParameterizedTypeReference<ApiResponse<AgentInvokeResponse>>() { })
                .transformDeferred(CircuitBreakerOperator.of(circuitBreaker))
                .flatMap(this::unwrap);
    }

    @Override
    public Mono<HealthView> health(String requestId) {
        return webClient.get()
                .uri("/internal/health")
                .header(ApiTypes.HEADER_REQUEST_ID, requestId)
                .retrieve()
                .onStatus(HttpStatusCode::isError, this::mapError)
                .bodyToMono(new ParameterizedTypeReference<ApiResponse<HealthView>>() { })
                .transformDeferred(CircuitBreakerOperator.of(circuitBreaker))
                .flatMap(this::unwrap);
    }

    @Override
    public Mono<DocListResponse> listDocs(String requestId) {
        return webClient.get()
                .uri("/internal/docs")
                .header(ApiTypes.HEADER_REQUEST_ID, requestId)
                .retrieve()
                .onStatus(HttpStatusCode::isError, this::mapError)
                .bodyToMono(new ParameterizedTypeReference<ApiResponse<DocListResponse>>() { })
                .transformDeferred(CircuitBreakerOperator.of(circuitBreaker))
                .flatMap(this::unwrap);
    }

    @Override
    public Mono<Map<String, Object>> tools(String requestId) {
        return webClient.get()
                .uri("/internal/tools/list")
                .header(ApiTypes.HEADER_REQUEST_ID, requestId)
                .retrieve()
                .onStatus(HttpStatusCode::isError, this::mapError)
                .bodyToMono(new ParameterizedTypeReference<ApiResponse<Map<String, Object>>>() { })
                .transformDeferred(CircuitBreakerOperator.of(circuitBreaker))
                .flatMap(this::unwrap);
    }

    @Override
    public Mono<Map<String, Object>> reloadTools(String requestId) {
        return webClient.post()
                .uri("/internal/tools/reload")
                .header(ApiTypes.HEADER_REQUEST_ID, requestId)
                .retrieve()
                .onStatus(HttpStatusCode::isError, this::mapError)
                .bodyToMono(new ParameterizedTypeReference<ApiResponse<Map<String, Object>>>() { })
                .transformDeferred(CircuitBreakerOperator.of(circuitBreaker))
                .flatMap(this::unwrap);
    }

    /** POST JSON 并解析响应包裹（统一注入头与熔断）。 */
    private <T> Mono<T> postJson(
            String path, Object body, String requestId, ParameterizedTypeReference<T> type) {
        return webClient.post()
                .uri(path)
                .header(ApiTypes.HEADER_REQUEST_ID, requestId)
                .contentType(MediaType.APPLICATION_JSON)
                .bodyValue(body)
                .retrieve()
                .onStatus(HttpStatusCode::isError, this::mapError)
                .bodyToMono(type)
                .transformDeferred(CircuitBreakerOperator.of(circuitBreaker));
    }

    private <T> Mono<T> unwrap(ApiResponse<T> response) {
        if (response == null || response.data() == null) {
            return Mono.error(new ApiException(ErrorCode.DEP_UNAVAILABLE, "Python 返回空响应"));
        }
        if (!"OK".equals(response.code())) {
            ErrorCode code = parseCode(response.code());
            return Mono.error(new ApiException(code, response.message()));
        }
        return Mono.just(response.data());
    }

    private Mono<Throwable> mapError(ClientResponse response) {
        return response.bodyToMono(String.class).defaultIfEmpty("").map(body -> {
            ErrorCode code;
            if (response.statusCode().value() == 401) {
                code = ErrorCode.UNAUTHORIZED;
            } else if (response.statusCode().value() == 404) {
                code = ErrorCode.NOT_FOUND;
            } else if (response.statusCode().value() == 400) {
                code = ErrorCode.INVALID_PARAM;
            } else {
                code = parseCode(extractCode(body));
            }
            return new ApiException(code, "Python 内部服务返回 " + response.statusCode());
        });
    }

    private static String extractCode(String body) {
        if (body == null || body.isBlank()) {
            return "";
        }
        int index = body.indexOf("\"code\"");
        if (index < 0) {
            return "";
        }
        int colon = body.indexOf(':', index);
        if (colon < 0) {
            return "";
        }
        int start = body.indexOf('"', colon);
        int end = start < 0 ? -1 : body.indexOf('"', start + 1);
        return start >= 0 && end > start ? body.substring(start + 1, end) : "";
    }

    private static ErrorCode parseCode(String value) {
        if (value == null || value.isBlank()) {
            return ErrorCode.DEP_UNAVAILABLE;
        }
        for (ErrorCode code : ErrorCode.values()) {
            if (code.value().equals(value)) {
                return code;
            }
        }
        return ErrorCode.DEP_UNAVAILABLE;
    }

    private ChatEvent toChatEvent(ServerSentEvent<String> event) {
        String name = event.event() == null || event.event().isBlank() ? "message" : event.event();
        String data = event.data() == null ? "{}" : event.data();
        Map<String, Object> payload;
        try {
            payload = objectMapper.readValue(data, new TypeReference<Map<String, Object>>() { });
        } catch (Exception exception) {
            payload = Map.of();
        }
        return new ChatEvent(
                name,
                asString(payload.get("delta")),
                asString(payload.get("citationId")),
                asString(payload.get("text")),
                asString(payload.get("source")),
                asMap(payload.get("locator")),
                asString(payload.get("answer")),
                asStringList(payload.get("citationIds")),
                asString(payload.get("route")),
                asBoolean(payload.get("degraded")),
                asBoolean(payload.get("cacheHit")),
                asBoolean(payload.get("truncated")),
                asBoolean(payload.get("clamped")),
                asString(payload.get("agentCallId")),
                asString(payload.get("code")),
                asString(payload.get("message")));
    }

    private static String asString(Object value) {
        return value == null ? null : String.valueOf(value);
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> asMap(Object value) {
        return value instanceof Map<?, ?> map ? (Map<String, Object>) map : null;
    }

    private static List<String> asStringList(Object value) {
        if (!(value instanceof List<?> list)) {
            return List.of();
        }
        return list.stream().map(String::valueOf).toList();
    }

    private static boolean asBoolean(Object value) {
        return Boolean.TRUE.equals(value);
    }
}
