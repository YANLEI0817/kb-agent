package com.enterprise.kb.gateway.ratelimit;

import com.enterprise.kb.gateway.common.ApiTypes;
import com.enterprise.kb.gateway.common.ApiTypes.ErrorCode;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ServerWebExchange;
import org.springframework.web.server.WebFilter;
import org.springframework.web.server.WebFilterChain;
import reactor.core.publisher.Mono;

/** 限流过滤器：鉴权后按 appId 扣减令牌，超限 429 RATE_LIMITED。 */
@Component
@Order(Ordered.HIGHEST_PRECEDENCE + 20)
public class RateLimitFilter implements WebFilter {

    private static final Logger LOG = LoggerFactory.getLogger(RateLimitFilter.class);

    private final RateLimitService rateLimitService;

    public RateLimitFilter(RateLimitService rateLimitService) {
        this.rateLimitService = rateLimitService;
    }

    @Override
    public Mono<Void> filter(ServerWebExchange exchange, WebFilterChain chain) {
        String appId = exchange.getAttribute(ApiTypes.ATTR_APP_ID);
        if (appId == null) {
            return chain.filter(exchange);
        }
        if (rateLimitService.tryAcquire(appId)) {
            return chain.filter(exchange);
        }
        LOG.warn("ratelimit.rejected appId={}", appId);
        exchange.getResponse().getHeaders().set("Retry-After", "1");
        return ApiTypes.writeError(exchange, ErrorCode.RATE_LIMITED.status(),
                ErrorCode.RATE_LIMITED, "请求过于频繁，请稍后重试");
    }
}
