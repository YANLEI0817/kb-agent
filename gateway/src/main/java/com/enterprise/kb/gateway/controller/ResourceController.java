package com.enterprise.kb.gateway.controller;

import com.enterprise.kb.gateway.common.ApiTypes;
import com.enterprise.kb.gateway.common.ApiTypes.ApiException;
import com.enterprise.kb.gateway.common.ApiTypes.ApiResponse;
import com.enterprise.kb.gateway.common.ApiTypes.ErrorCode;
import com.enterprise.kb.gateway.degradation.LocalFallbackService;
import com.enterprise.kb.gateway.dto.AgentDtos.AgentInvokeRequest;
import com.enterprise.kb.gateway.dto.AgentDtos.AgentInvokeResponse;
import com.enterprise.kb.gateway.dto.DocumentDtos.ChunkResponse;
import com.enterprise.kb.gateway.dto.DocumentDtos.DocListResponse;
import com.enterprise.kb.gateway.dto.DocumentDtos.IngestRequest;
import com.enterprise.kb.gateway.dto.DocumentDtos.IngestResponse;
import com.enterprise.kb.gateway.dto.DocumentDtos.RetrieveRequest;
import com.enterprise.kb.gateway.dto.DocumentDtos.RetrieveResponse;
import com.enterprise.kb.gateway.service.DocumentService;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Map;
import org.springframework.core.io.buffer.DataBuffer;
import org.springframework.core.io.buffer.DataBufferUtils;
import org.springframework.http.MediaType;
import org.springframework.http.codec.multipart.FilePart;
import org.springframework.http.codec.multipart.Part;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestPart;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.server.ServerWebExchange;
import reactor.core.publisher.Mono;

/** I2–I5 资源接口 + I7 /health 别名（/actuator/health 由 Actuator 提供）。 */
@RestController
public class ResourceController {

    private final DocumentService documentService;
    private final LocalFallbackService fallbackService;

    public ResourceController(DocumentService documentService, LocalFallbackService fallbackService) {
        this.documentService = documentService;
        this.fallbackService = fallbackService;
    }

    @PostMapping(value = "/api/v1/docs/ingest", consumes = MediaType.APPLICATION_JSON_VALUE)
    public Mono<ApiResponse<IngestResponse>> ingestJson(
            @RequestBody IngestRequest request, ServerWebExchange exchange) {
        return documentService.ingest(request, requestId(exchange))
                .map(ApiResponse::ok);
    }

    /**
     * I2 文件入库（WebFlux multipart）。
     *
     * <p>必须使用响应式的 {@link FilePart}：servlet 的 {@code MultipartFile} 在 WebFlux 下无法绑定，
     * 会先抛 415 再被兜底异常处理转成 500。此处以 {@code DataBufferUtils.join} 聚合字节并显式释放
     * DataBuffer，上限设为 20MB+1 字节，以便精确区分「恰好 20MB」与「超过 20MB」（超限由
     * GlobalExceptionHandler 的 DataBufferLimitException 处理器返回 413）。
     */
    @PostMapping(value = "/api/v1/docs/ingest", consumes = MediaType.MULTIPART_FORM_DATA_VALUE)
    public Mono<ApiResponse<IngestResponse>> ingestFile(
            @RequestPart(value = "file", required = false) FilePart file,
            @RequestPart(value = "docId", required = false) Part docIdPart,
            @RequestPart(value = "meta", required = false) Part metaPart,
            ServerWebExchange exchange) {
        if (file == null || file.filename() == null || file.filename().isBlank()) {
            return Mono.error(new ApiException(ErrorCode.INVALID_PARAM, "缺少上传文件"));
        }
        final String filename = file.filename();
        final String requestId = requestId(exchange);
        return readBytes(file)
                .defaultIfEmpty(new byte[0])
                .flatMap(content -> Mono.zip(readPartText(docIdPart), readPartText(metaPart))
                        .flatMap(parts -> documentService.ingestFile(
                                blankToNull(parts.getT1()),
                                filename,
                                content,
                                blankToNull(parts.getT2()),
                                requestId)))
                .map(ApiResponse::ok);
    }

    /** 聚合 Part 的全部字节并释放 DataBuffer（上限 20MB+1 字节，超限抛 DataBufferLimitException）。 */
    private static Mono<byte[]> readBytes(Part part) {
        return DataBufferUtils.join(part.content(), ApiTypes.MAX_UPLOAD_BYTES + 1)
                .map(ResourceController::toBytes);
    }

    /** 读取普通表单字段文本（可缺省，缺省视为空串）。 */
    private static Mono<String> readPartText(Part part) {
        if (part == null) {
            return Mono.just("");
        }
        return DataBufferUtils.join(part.content())
                .map(buffer -> new String(toBytes(buffer), StandardCharsets.UTF_8).trim())
                .defaultIfEmpty("");
    }

    private static byte[] toBytes(DataBuffer buffer) {
        try {
            byte[] bytes = new byte[buffer.readableByteCount()];
            buffer.read(bytes);
            return bytes;
        } finally {
            DataBufferUtils.release(buffer);
        }
    }

    private static String blankToNull(String value) {
        return value == null || value.isBlank() ? null : value;
    }

    @PostMapping("/api/v1/retrieve")
    public Mono<ApiResponse<RetrieveResponse>> retrieve(
            @RequestBody RetrieveRequest request, ServerWebExchange exchange) {
        return documentService.retrieve(request, requestId(exchange)).map(ApiResponse::ok);
    }

    @GetMapping("/api/v1/docs/{docId}/chunks/{chunkId}")
    public Mono<ApiResponse<ChunkResponse>> chunk(
            @PathVariable String docId, @PathVariable String chunkId, ServerWebExchange exchange) {
        return documentService.chunk(docId, chunkId, requestId(exchange)).map(ApiResponse::ok);
    }

    @PostMapping("/api/v1/agent/invoke")
    public Mono<ApiResponse<AgentInvokeResponse>> invoke(
            @RequestBody AgentInvokeRequest request, ServerWebExchange exchange) {
        return documentService.invoke(request, requestId(exchange)).map(ApiResponse::ok);
    }

    /** 文档列表（只读）：供控制台查看已入库文档。 */
    @GetMapping("/api/v1/docs")
    public Mono<ApiResponse<DocListResponse>> listDocs(ServerWebExchange exchange) {
        return documentService.listDocs(requestId(exchange)).map(ApiResponse::ok);
    }

    /** MCP 工具声明列表（只读）。 */
    @GetMapping("/api/v1/tools")
    public Mono<ApiResponse<Map<String, Object>>> listTools(ServerWebExchange exchange) {
        return documentService.listTools(requestId(exchange)).map(ApiResponse::ok);
    }

    /** MCP 工具声明热加载。 */
    @PostMapping("/api/v1/tools/reload")
    public Mono<ApiResponse<Map<String, Object>>> reloadTools(ServerWebExchange exchange) {
        return documentService.reloadTools(requestId(exchange)).map(ApiResponse::ok);
    }

    /** I7 /health 别名：overall 恒 UP，details.kbAgent.reachable 反映 Python 可达性（A7）。 */
    @GetMapping("/health")
    public Mono<Map<String, Object>> health() {
        return fallbackService.reachable().map(reachable -> {
            Map<String, Object> agentDetail = new HashMap<>();
            agentDetail.put("reachable", reachable);
            agentDetail.put("status", reachable ? "UP" : "DOWN");
            Map<String, Object> details = new HashMap<>();
            details.put("kbAgent", agentDetail);
            Map<String, Object> view = new HashMap<>();
            view.put("status", "UP");
            view.put("details", details);
            return view;
        });
    }

    private static String requestId(ServerWebExchange exchange) {
        return exchange.getAttributeOrDefault(ApiTypes.ATTR_REQUEST_ID, ApiTypes.newRequestId());
    }
}
