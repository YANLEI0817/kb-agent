package com.enterprise.kb.gateway;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

/**
 * Java 网关启动类。
 *
 * <p>全链路响应式（WebFlux），鉴权与限流由自定义 WebFilter 承担，
 * Spring Security 仅提供类型支持（在 AppConfig 中全部 permitAll）。
 */
@SpringBootApplication
public class GatewayApplication {

    public static void main(String[] args) {
        SpringApplication.run(GatewayApplication.class, args);
    }
}
