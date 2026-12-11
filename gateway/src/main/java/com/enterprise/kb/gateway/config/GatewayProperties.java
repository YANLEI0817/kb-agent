package com.enterprise.kb.gateway.config;

import org.springframework.boot.context.properties.ConfigurationProperties;

/**
 * 网关 typed 配置（绑定 gateway.* 环境变量）。
 */
@ConfigurationProperties(prefix = "gateway")
public class GatewayProperties {

    private String mode = "memory";
    private String cacheMode = "memory";
    private final Auth auth = new Auth();
    private final RateLimit rateLimit = new RateLimit();
    private final Agent agent = new Agent();

    public String getMode() {
        return mode;
    }

    public void setMode(String mode) {
        this.mode = mode;
    }

    public String getCacheMode() {
        return cacheMode;
    }

    public void setCacheMode(String cacheMode) {
        this.cacheMode = cacheMode;
    }

    public Auth getAuth() {
        return auth;
    }

    public RateLimit getRateLimit() {
        return rateLimit;
    }

    public Agent getAgent() {
        return agent;
    }

    /** I6 鉴权配置。 */
    public static class Auth {
        private String appId = "demo-app";
        private String appSecret = "demo-secret-change-me";
        private String secret = "change-me-auth-secret";
        private long expireSeconds = 3600L;

        public String getAppId() {
            return appId;
        }

        public void setAppId(String appId) {
            this.appId = appId;
        }

        public String getAppSecret() {
            return appSecret;
        }

        public void setAppSecret(String appSecret) {
            this.appSecret = appSecret;
        }

        public String getSecret() {
            return secret;
        }

        public void setSecret(String secret) {
            this.secret = secret;
        }

        public long getExpireSeconds() {
            return expireSeconds;
        }

        public void setExpireSeconds(long expireSeconds) {
            this.expireSeconds = expireSeconds;
        }
    }

    /** 令牌桶配置。 */
    public static class RateLimit {
        private int capacity = 60;
        private double refillPerSecond = 1.0;

        public int getCapacity() {
            return capacity;
        }

        public void setCapacity(int capacity) {
            this.capacity = capacity;
        }

        public double getRefillPerSecond() {
            return refillPerSecond;
        }

        public void setRefillPerSecond(double refillPerSecond) {
            this.refillPerSecond = refillPerSecond;
        }
    }

    /** Python 内部服务连接配置。 */
    public static class Agent {
        private String baseUrl = "http://127.0.0.1:8001";
        private String internalToken = "change-me-internal-token";
        private int connectTimeoutMs = 500;
        private int responseTimeoutMs = 3000;

        public String getBaseUrl() {
            return baseUrl;
        }

        public void setBaseUrl(String baseUrl) {
            this.baseUrl = baseUrl;
        }

        public String getInternalToken() {
            return internalToken;
        }

        public void setInternalToken(String internalToken) {
            this.internalToken = internalToken;
        }

        public int getConnectTimeoutMs() {
            return connectTimeoutMs;
        }

        public void setConnectTimeoutMs(int connectTimeoutMs) {
            this.connectTimeoutMs = connectTimeoutMs;
        }

        public int getResponseTimeoutMs() {
            return responseTimeoutMs;
        }

        public void setResponseTimeoutMs(int responseTimeoutMs) {
            this.responseTimeoutMs = responseTimeoutMs;
        }
    }
}
