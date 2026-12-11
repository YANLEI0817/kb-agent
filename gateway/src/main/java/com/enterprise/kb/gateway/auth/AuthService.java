package com.enterprise.kb.gateway.auth;

import com.enterprise.kb.gateway.common.ApiTypes;
import com.enterprise.kb.gateway.common.ApiTypes.ApiException;
import com.enterprise.kb.gateway.common.ApiTypes.ErrorCode;
import com.enterprise.kb.gateway.dto.AgentDtos.Claims;
import com.enterprise.kb.gateway.config.GatewayProperties;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.Base64;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import org.springframework.stereotype.Service;

/**
 * 零 JWT 依赖的 HMAC-SHA256 自签 Token。
 *
 * <p>格式：{appId}.{expireAtMillis}.{base64url(hmacSha256(payload))}
 */
@Service
public class AuthService {

    private static final String HMAC_ALGORITHM = "HmacSHA256";

    private final GatewayProperties properties;
    private final String signingKey;

    public AuthService(GatewayProperties properties) {
        this.properties = properties;
        this.signingKey = properties.getAuth().getSecret();
    }

    /** 校验 appId/secret 并签发 accessToken。 */
    public ApiTypes.ApiResponse<com.enterprise.kb.gateway.dto.AgentDtos.TokenResponse> issue(
            String appId, String secret) {
        if (appId == null || appId.isBlank() || secret == null || secret.isBlank()
                || !ApiTypes.constantTimeEquals(appId, properties.getAuth().getAppId())
                || !ApiTypes.constantTimeEquals(secret, properties.getAuth().getAppSecret())) {
            throw new ApiException(ErrorCode.UNAUTHORIZED, "appId 或 secret 错误");
        }
        long expiresIn = properties.getAuth().getExpireSeconds();
        long expireAtMillis = System.currentTimeMillis() + expiresIn * 1000L;
        String payload = appId + "." + expireAtMillis;
        String token = payload + "." + sign(payload);
        return ApiTypes.ApiResponse.ok(
                new com.enterprise.kb.gateway.dto.AgentDtos.TokenResponse(token, expiresIn));
    }

    /** 校验 Token：格式、过期时间、HMAC 签名。失败抛 UNAUTHORIZED。 */
    public Claims verify(String token) {
        if (token == null || token.isBlank()) {
            throw new ApiException(ErrorCode.UNAUTHORIZED, "缺少 accessToken");
        }
        String[] parts = token.split("\\.", -1);
        if (parts.length != 3) {
            throw new ApiException(ErrorCode.UNAUTHORIZED, "accessToken 格式错误");
        }
        String payload = parts[0] + "." + parts[1];
        long expireAtMillis;
        try {
            expireAtMillis = Long.parseLong(parts[1]);
        } catch (NumberFormatException exception) {
            throw new ApiException(ErrorCode.UNAUTHORIZED, "accessToken 格式错误");
        }
        if (expireAtMillis <= System.currentTimeMillis()) {
            throw new ApiException(ErrorCode.UNAUTHORIZED, "accessToken 已过期");
        }
        if (!ApiTypes.constantTimeEquals(sign(payload), parts[2])) {
            throw new ApiException(ErrorCode.UNAUTHORIZED, "accessToken 签名错误");
        }
        return new Claims(parts[0], expireAtMillis);
    }

    private String sign(String payload) {
        try {
            Mac mac = Mac.getInstance(HMAC_ALGORITHM);
            mac.init(new SecretKeySpec(signingKey.getBytes(StandardCharsets.UTF_8), HMAC_ALGORITHM));
            return Base64.getUrlEncoder().withoutPadding()
                    .encodeToString(mac.doFinal(payload.getBytes(StandardCharsets.UTF_8)));
        } catch (Exception exception) {
            throw new ApiException(ErrorCode.INTERNAL, "Token 签名失败");
        }
    }

    /** 当前配置的 appId（供 filter 写入上下文）。 */
    public String configuredAppId() {
        return properties.getAuth().getAppId();
    }
}
