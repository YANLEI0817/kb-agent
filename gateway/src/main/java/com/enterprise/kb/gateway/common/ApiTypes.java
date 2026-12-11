package com.enterprise.kb.gateway.common;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.Locale;
import java.util.UUID;
import java.util.regex.Pattern;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.web.server.ServerWebExchange;
import reactor.core.publisher.Mono;

/** 跨语言共享契约：错误码、响应包裹、常量与追踪工具（DESIGN §7）。 */
public final class ApiTypes {

    private ApiTypes() {
    }

    private static final ObjectMapper MAPPER = new ObjectMapper();

    public static final String HEADER_AUTHORIZATION = "Authorization";
    public static final String HEADER_INTERNAL_TOKEN = "X-Internal-Token";
    public static final String HEADER_REQUEST_ID = "X-Request-Id";
    public static final String HEADER_X_MODE = "X-Mode";
    public static final String BEARER_PREFIX = "Bearer ";
    public static final String ATTR_APP_ID = "kb.appId";
    public static final String ATTR_REQUEST_ID = "kb.requestId";
    public static final String ATTR_SESSION_ID = "kb.sessionId";

    public static final Pattern SESSION_ID_PATTERN = Pattern.compile("^sess_[0-9a-f]{16}$");

    public static final int MAX_QUESTION_CHARS = 2000;
    public static final int MAX_UPLOAD_BYTES = 20 * 1024 * 1024;
    public static final int DEFAULT_TOP_K = 5;
    public static final int MAX_TOP_K = 20;
    public static final int MIN_TOP_K = 1;

    /** 与 Python ErrorCode / DESIGN §7.2 完全一致的字符串。 */
    public enum ErrorCode {
        INVALID_PARAM("INVALID_PARAM", 400),
        UNSUPPORTED_FORMAT("UNSUPPORTED_FORMAT", 400),
        UNAUTHORIZED("UNAUTHORIZED", 401),
        FORBIDDEN("FORBIDDEN", 403),
        NOT_FOUND("NOT_FOUND", 404),
        RATE_LIMITED("RATE_LIMITED", 429),
        INTERNAL("INTERNAL", 500),
        DEP_UNAVAILABLE("DEP_UNAVAILABLE", 503),
        TIMEOUT("TIMEOUT", 504);

        private final String value;
        private final int httpStatus;

        ErrorCode(String value, int httpStatus) {
            this.value = value;
            this.httpStatus = httpStatus;
        }

        public String value() {
            return value;
        }

        public int httpStatus() {
            return httpStatus;
        }

        public HttpStatus status() {
            return HttpStatus.valueOf(httpStatus);
        }
    }

    /** 非 SSE 接口统一包裹。 */
    public record ApiResponse<T>(String code, T data, String message) {

        public static <T> ApiResponse<T> ok(T data) {
            return new ApiResponse<>("OK", data, "ok");
        }

        public static <T> ApiResponse<T> fail(ErrorCode code, String message) {
            return new ApiResponse<>(code.value(), null, message);
        }
    }

    /** 统一业务异常。 */
    public static class ApiException extends RuntimeException {
        private final ErrorCode errorCode;
        private final HttpStatus status;
        private final Object data;

        public ApiException(ErrorCode errorCode, String message) {
            this(errorCode, message, errorCode.status(), null);
        }

        public ApiException(ErrorCode errorCode, String message, HttpStatus status, Object data) {
            super(message);
            this.errorCode = errorCode;
            this.status = status;
            this.data = data;
        }

        public ErrorCode getErrorCode() {
            return errorCode;
        }

        public HttpStatus getStatus() {
            return status;
        }

        public Object getData() {
            return data;
        }
    }

    /** 生成 req_{uuid4hex}（32 位小写十六进制）。 */
    public static String newRequestId() {
        return "req_" + UUID.randomUUID().toString().replace("-", "").toLowerCase(Locale.ROOT);
    }

    /** 生成 sess_{uuid4hex[:16]}。 */
    public static String newSessionId() {
        return "sess_" + UUID.randomUUID().toString().replace("-", "").substring(0, 16);
    }

    /** 过滤器内直接写错误响应（@RestControllerAdvice 不覆盖 WebFilter）。 */
    public static Mono<Void> writeError(
            ServerWebExchange exchange, HttpStatus status, ErrorCode code, String message) {
        exchange.getResponse().setStatusCode(status);
        exchange.getResponse().getHeaders().setContentType(MediaType.APPLICATION_JSON);
        exchange.getResponse().getHeaders().set(HEADER_REQUEST_ID,
                exchange.getAttributeOrDefault(ATTR_REQUEST_ID, ""));
        try {
            byte[] bytes = MAPPER.writeValueAsBytes(
                    ApiResponse.fail(code, message == null ? code.name() : message));
            return exchange.getResponse().writeWith(
                    Mono.just(exchange.getResponse().bufferFactory().wrap(bytes)));
        } catch (Exception exception) {
            return exchange.getResponse().setComplete();
        }
    }

    /** ISO 8601 UTC 时间戳。 */
    public static String utcNow() {
        return Instant.now().toString();
    }

    /** 常量时间比较（鉴权签名/内网 Token）。 */
    public static boolean constantTimeEquals(String left, String right) {
        if (left == null || right == null) {
            return false;
        }
        byte[] a = left.getBytes(StandardCharsets.UTF_8);
        byte[] b = right.getBytes(StandardCharsets.UTF_8);
        return java.security.MessageDigest.isEqual(a, b);
    }
}
