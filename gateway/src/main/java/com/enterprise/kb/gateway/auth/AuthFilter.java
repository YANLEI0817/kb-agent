package com.enterprise.kb.gateway.auth;

import com.enterprise.kb.gateway.common.ApiTypes;
import com.enterprise.kb.gateway.common.ApiTypes.ApiException;
import com.enterprise.kb.gateway.common.ApiTypes.ErrorCode;
import com.enterprise.kb.gateway.dto.AgentDtos.Claims;
import com.enterprise.kb.gateway.config.GatewayProperties;
import org.slf4j.MDC;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.http.HttpMethod;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ServerWebExchange;
import org.springframework.web.server.WebFilter;
import org.springframework.web.server.WebFilterChain;
import reactor.core.publisher.Mono;

/** 鉴权过滤器：白名单仅 I6/I7，其余校验 Bearer Token；同时注入 requestId。 */
@Component
@Order(Ordered.HIGHEST_PRECEDENCE + 10)
public class AuthFilter implements WebFilter {

    private final AuthService authService;
    private final GatewayProperties properties;

    public AuthFilter(AuthService authService, GatewayProperties properties) {
        this.authService = authService;
        this.properties = properties;
    }

    @Override
    public Mono<Void> filter(ServerWebExchange exchange, WebFilterChain chain) {
        String path = exchange.getRequest().getPath().value();
        String method = exchange.getRequest().getMethod() == null
                ? "" : exchange.getRequest().getMethod().name();
        String incomingId = exchange.getRequest().getHeaders().getFirst(ApiTypes.HEADER_REQUEST_ID);
        String requestId = incomingId != null && !incomingId.isBlank()
                ? incomingId : ApiTypes.newRequestId();
        exchange.getAttributes().put(ApiTypes.ATTR_REQUEST_ID, requestId);
        exchange.getResponse().getHeaders().set(ApiTypes.HEADER_REQUEST_ID, requestId);

        if (isWhitelisted(path, method)) {
            return withMdc(exchange, requestId, "", chain.filter(exchange));
        }

        String authorization = exchange.getRequest().getHeaders().getFirst(ApiTypes.HEADER_AUTHORIZATION);
        if (authorization == null || !authorization.startsWith(ApiTypes.BEARER_PREFIX)) {
            return ApiTypes.writeError(exchange, ErrorCode.UNAUTHORIZED.status(),
                    ErrorCode.UNAUTHORIZED, "缺失 Bearer accessToken");
        }
        try {
            Claims claims = authService.verify(
                    authorization.substring(ApiTypes.BEARER_PREFIX.length()).trim());
            exchange.getAttributes().put(ApiTypes.ATTR_APP_ID, claims.appId());
            return withMdc(exchange, requestId, claims.appId(), chain.filter(exchange));
        } catch (ApiException exception) {
            return ApiTypes.writeError(exchange, exception.getStatus(),
                    exception.getErrorCode(), exception.getMessage());
        }
    }

    private Mono<Void> withMdc(
            ServerWebExchange exchange, String requestId, String appId, Mono<Void> source) {
        return Mono.defer(() -> {
            MDC.put("requestId", requestId);
            MDC.put("mode", properties.getMode());
            if (!appId.isEmpty()) {
                MDC.put("appId", appId);
            }
            return source;
        }).doFinally(signal -> MDC.clear());
    }

    private static boolean isWhitelisted(String path, String method) {
        if (HttpMethod.POST.matches(method) && "/api/v1/auth/token".equals(path)) {
            return true;
        }
        if (!HttpMethod.GET.matches(method)) {
            return false;
        }
        return "/".equals(path)
                || "/index.html".equals(path)
                || path.startsWith("/assets/")
                || "/actuator/health".equals(path)
                || "/health".equals(path)
                || path.startsWith("/actuator/health/");
    }
}
