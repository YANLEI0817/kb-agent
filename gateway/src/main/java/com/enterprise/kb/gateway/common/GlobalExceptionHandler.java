package com.enterprise.kb.gateway.common;

import com.enterprise.kb.gateway.common.ApiTypes.ApiException;
import com.enterprise.kb.gateway.common.ApiTypes.ApiResponse;
import com.enterprise.kb.gateway.common.ApiTypes.ErrorCode;
import java.util.List;
import java.util.Map;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.core.io.buffer.DataBufferLimitException;
import org.springframework.core.codec.DecodingException;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.bind.support.WebExchangeBindException;
import org.springframework.web.reactive.resource.NoResourceFoundException;
import org.springframework.web.server.ServerWebInputException;
import org.springframework.web.server.UnsupportedMediaTypeStatusException;

/** 控制器异常统一转换为 {code,data,message}。 */
@RestControllerAdvice
public class GlobalExceptionHandler {

    private static final Logger LOG = LoggerFactory.getLogger(GlobalExceptionHandler.class);

    private static final String MSG_UPLOAD_TOO_LARGE = "文件超过 20MB 上限";
    private static final String MSG_BAD_REQUEST = "请求媒体类型或参数不合法";

    @ExceptionHandler(ApiException.class)
    public ResponseEntity<ApiResponse<Object>> handleApiException(ApiException exception) {
        LOG.warn("api.exception code={} message={}", exception.getErrorCode().value(), exception.getMessage());
        ApiResponse<Object> body = new ApiResponse<>(
                exception.getErrorCode().value(), exception.getData(), exception.getMessage());
        return ResponseEntity.status(exception.getStatus()).body(body);
    }

    @ExceptionHandler(WebExchangeBindException.class)
    public ResponseEntity<ApiResponse<Object>> handleBindException(WebExchangeBindException exception) {
        List<Map<String, String>> errors = exception.getFieldErrors().stream()
                .map(error -> Map.of("field", error.getField(), "message",
                        error.getDefaultMessage() == null ? "invalid" : error.getDefaultMessage()))
                .toList();
        ApiResponse<Object> body = new ApiResponse<>(ErrorCode.INVALID_PARAM.value(), errors, "请求参数不合法");
        return ResponseEntity.badRequest().body(body);
    }

    /** 请求体超出编解码器内存上限（如 >20MB 上传）：按接口契约返回 413。 */
    @ExceptionHandler(DataBufferLimitException.class)
    public ResponseEntity<ApiResponse<Object>> handleDataBufferLimit(DataBufferLimitException exception) {
        LOG.warn("api.payload_too_large message={}", exception.getMessage());
        return payloadTooLarge();
    }

    /**
     * 415（媒体类型不支持）与 400（请求体/参数无法解析）统一收敛为 400 INVALID_PARAM，
     * 避免落到兜底 Exception 处理器被误报成 500。若根因是内存上限，则返回 413。
     */
    @ExceptionHandler({UnsupportedMediaTypeStatusException.class, ServerWebInputException.class})
    public ResponseEntity<ApiResponse<Object>> handleBadRequest(Exception exception) {
        if (causedByDataBufferLimit(exception)) {
            LOG.warn("api.payload_too_large type={}", exception.getClass().getSimpleName());
            return payloadTooLarge();
        }
        LOG.warn("api.badrequest type={} message={}",
                exception.getClass().getSimpleName(), exception.getMessage());
        return badRequest();
    }

    @ExceptionHandler(IllegalArgumentException.class)
    public ResponseEntity<ApiResponse<Object>> handleIllegalArgument(IllegalArgumentException exception) {
        ApiResponse<Object> body = ApiResponse.fail(ErrorCode.INVALID_PARAM, exception.getMessage());
        return ResponseEntity.badRequest().body(body);
    }

    /**
     * 请求体解码失败（如 multipart 缺少 boundary）属于客户端错误，统一 400；
     * 若原因是内存上限则 413。否则会被兜底 Exception 处理器误报为 500。
     */
    @ExceptionHandler(DecodingException.class)
    public ResponseEntity<ApiResponse<Object>> handleDecoding(DecodingException exception) {
        if (causedByDataBufferLimit(exception)) {
            return payloadTooLarge();
        }
        LOG.warn("api.decoding type={} message={}",
                exception.getClass().getSimpleName(), exception.getMessage());
        return badRequest();
    }

    /** 未匹配到任何路由时返回 404 NOT_FOUND，而不是 500。 */
    @ExceptionHandler(NoResourceFoundException.class)
    public ResponseEntity<ApiResponse<Object>> handleNoResource(NoResourceFoundException exception) {
        LOG.warn("api.notfound message={}", exception.getMessage());
        ApiResponse<Object> body = ApiResponse.fail(ErrorCode.NOT_FOUND, "请求的资源不存在");
        return ResponseEntity.status(HttpStatus.NOT_FOUND).body(body);
    }

    @ExceptionHandler(Exception.class)
    public ResponseEntity<ApiResponse<Object>> handleUnexpected(Exception exception) {
        LOG.error("api.unexpected", exception);
        ApiResponse<Object> body = ApiResponse.fail(ErrorCode.INTERNAL, "服务内部错误");
        return ResponseEntity.status(ErrorCode.INTERNAL.httpStatus()).body(body);
    }

    private static ResponseEntity<ApiResponse<Object>> payloadTooLarge() {
        ApiResponse<Object> body = ApiResponse.fail(ErrorCode.INVALID_PARAM, MSG_UPLOAD_TOO_LARGE);
        return ResponseEntity.status(HttpStatus.PAYLOAD_TOO_LARGE).body(body);
    }

    private static ResponseEntity<ApiResponse<Object>> badRequest() {
        ApiResponse<Object> body = ApiResponse.fail(ErrorCode.INVALID_PARAM, MSG_BAD_REQUEST);
        return ResponseEntity.badRequest().body(body);
    }

    /** 逐层遍历 cause 链，识别被包装的内存上限异常。 */
    private static boolean causedByDataBufferLimit(Throwable throwable) {
        Throwable current = throwable;
        int depth = 0;
        while (current != null && depth < 16) {
            if (current instanceof DataBufferLimitException) {
                return true;
            }
            current = current.getCause();
            depth++;
        }
        return false;
    }
}
