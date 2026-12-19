package com.enterprise.kb.gateway.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.enterprise.kb.gateway.client.AgentClient;
import com.enterprise.kb.gateway.cache.QaCache;
import com.enterprise.kb.gateway.common.ApiTypes;
import com.enterprise.kb.gateway.common.ApiTypes.ApiException;
import com.enterprise.kb.gateway.common.ApiTypes.ErrorCode;
import com.enterprise.kb.gateway.dto.AgentDtos.AgentInvokeRequest;
import com.enterprise.kb.gateway.dto.AgentDtos.AgentInvokeResponse;
import com.enterprise.kb.gateway.dto.DocumentDtos.ChunkResponse;
import com.enterprise.kb.gateway.dto.DocumentDtos.DocListResponse;
import com.enterprise.kb.gateway.dto.DocumentDtos.IngestRequest;
import com.enterprise.kb.gateway.dto.DocumentDtos.IngestResponse;
import com.enterprise.kb.gateway.dto.DocumentDtos.RetrieveRequest;
import com.enterprise.kb.gateway.dto.DocumentDtos.RetrieveResponse;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import reactor.core.publisher.Mono;

/** I2–I5 跨服务代理与公网侧输入校验。 */
@Service
public class DocumentService {

    private static final Set<String> ALLOWED_FORMATS =
            Set.of("txt", "md", "pdf", "docx");

    private final AgentClient agentClient;
    private final ObjectMapper objectMapper;

    private final QaCache cache;

    public DocumentService(AgentClient agentClient, ObjectMapper objectMapper, QaCache cache) {
        this.cache = cache;
        this.agentClient = agentClient;
        this.objectMapper = objectMapper;
    }

    private Mono<IngestResponse> refreshCache(IngestResponse response) {
        // 批量请求中即使第一项重复，后面的文档也可能是新写入。
        boolean changed = response.results() == null || response.results().isEmpty()
                ? !response.duplicate() && response.chunkCount() > 0
                : response.results().stream().anyMatch(item -> item.ok() && !item.duplicate());
        if (!changed) return Mono.just(response);
        return cache.advanceVersion().onErrorResume(error -> {
            org.slf4j.LoggerFactory.getLogger(DocumentService.class)
                    .warn("Document persisted, cache refresh failed", error);
            return Mono.empty();
        }).thenReturn(response);
    }

    /** I2 文本入库。 */
    public Mono<IngestResponse> ingest(IngestRequest request, String requestId) {
        if (request == null || ((request.text() == null || request.text().isBlank())
                && (request.documents() == null || request.documents().isEmpty()))) {
            return Mono.error(new ApiException(ErrorCode.INVALID_PARAM, "text 或 documents 不能为空"));
        }
        if (request.documents() == null && request.text().length() > ApiTypes.MAX_QUESTION_CHARS * 10) {
            return Mono.error(new ApiException(ErrorCode.INVALID_PARAM, "文本过长"));
        }
        return agentClient.ingest(request, requestId)
                .flatMap(this::refreshCache)
                .onErrorMap(this::mapError);
    }

    /** I2 文件入库：扩展名白名单 + ≤20MB。 */
    public Mono<IngestResponse> ingestFile(
            String docId,
            String filename,
            byte[] content,
            String metaJson,
            String requestId) {
        String safeName = filename == null ? "" : filename;
        int dot = safeName.lastIndexOf('.');
        String extension = dot < 0 ? "" : safeName.substring(dot + 1).toLowerCase(Locale.ROOT);
        if (!ALLOWED_FORMATS.contains(extension)) {
            return Mono.error(new ApiException(ErrorCode.UNSUPPORTED_FORMAT,
                    "不支持的文件格式: ." + extension));
        }
        if (content == null || content.length == 0) {
            return Mono.error(new ApiException(ErrorCode.INVALID_PARAM, "文件不能为空"));
        }
        if (content.length > ApiTypes.MAX_UPLOAD_BYTES) {
            return Mono.error(new ApiException(ErrorCode.INVALID_PARAM,
                    "文件超过 20MB 上限", HttpStatus.PAYLOAD_TOO_LARGE, null));
        }
        Map<String, String> meta = Map.of("source", safeName, "title", safeName);
        if (metaJson != null && !metaJson.isBlank()) {
            try {
                @SuppressWarnings("unchecked")
                Map<String, Object> parsed = objectMapper.readValue(metaJson, Map.class);
                String title = parsed.get("title") == null ? safeName : String.valueOf(parsed.get("title"));
                String source = parsed.get("source") == null ? safeName : String.valueOf(parsed.get("source"));
                meta = Map.of("title", title, "source", source);
            } catch (Exception exception) {
                return Mono.error(new ApiException(ErrorCode.INVALID_PARAM, "meta 不是合法 JSON"));
            }
        }
        return agentClient.ingestFile(docId, safeName, content, meta, requestId)
                .flatMap(this::refreshCache)
                .onErrorMap(this::mapError);
    }

    /**
     * I3 检索。
     *
     * <p>公网侧先把 topK 钳制到 [1,20] 再下发给 Python；但 Python 只看到已钳制值，
     * 其返回的 clamped 恒为 false，因此必须把「本次是否越界」这一事实在网关侧合并回响应。
     */
    public Mono<RetrieveResponse> retrieve(RetrieveRequest request, String requestId) {
        if (request == null || request.query() == null || request.query().isBlank()) {
            return Mono.error(new ApiException(ErrorCode.INVALID_PARAM, "query 不能为空"));
        }
        int requestedTopK = request.topK() == null ? ApiTypes.DEFAULT_TOP_K : request.topK();
        int boundedTopK = Math.max(1, Math.min(ApiTypes.MAX_TOP_K, requestedTopK));
        boolean clamped = requestedTopK != boundedTopK;
        RetrieveRequest bounded = new RetrieveRequest(request.query(), boundedTopK);
        return agentClient.retrieve(bounded, requestId)
                .map(resp -> new RetrieveResponse(resp.chunks(), resp.count(), resp.clamped() || clamped))
                .onErrorMap(this::mapError);
    }

    /** I4 引用跳原文。 */
    public Mono<ChunkResponse> chunk(String docId, String chunkId, String requestId) {
        if (docId == null || docId.isBlank() || chunkId == null || chunkId.isBlank()) {
            return Mono.error(new ApiException(ErrorCode.INVALID_PARAM, "docId/chunkId 不能为空"));
        }
        return agentClient.chunk(docId, chunkId, requestId).onErrorMap(this::mapError);
    }

    /** I5 Agent 调用。 */
    public Mono<AgentInvokeResponse> invoke(AgentInvokeRequest request, String requestId) {
        if (request == null || request.question() == null || request.question().isBlank()) {
            return Mono.error(new ApiException(ErrorCode.INVALID_PARAM, "question 不能为空"));
        }
        if (request.sessionId() != null
                && !ApiTypes.SESSION_ID_PATTERN.matcher(request.sessionId()).matches()) {
            return Mono.error(new ApiException(ErrorCode.INVALID_PARAM, "sessionId 格式不合法"));
        }
        return agentClient.invoke(request, requestId).onErrorMap(this::mapError);
    }

    /** 文档列表（只读，代理 Python /internal/docs）。 */
    public Mono<DocListResponse> listDocs(String requestId) {
        return agentClient.listDocs(requestId).onErrorMap(this::mapError);
    }

    /** MCP 工具声明列表。 */
    public Mono<Map<String, Object>> listTools(String requestId) {
        return agentClient.tools(requestId).onErrorMap(this::mapError);
    }

    /** MCP 工具声明热加载。 */
    public Mono<Map<String, Object>> reloadTools(String requestId) {
        return agentClient.reloadTools(requestId).onErrorMap(this::mapError);
    }

    private Throwable mapError(Throwable throwable) {
        if (throwable instanceof ApiException) {
            return throwable;
        }
        return new ApiException(ErrorCode.DEP_UNAVAILABLE, "Python 内部服务不可用");
    }
}
