package com.securitymodel.infrastructure.security;

import com.securitymodel.infrastructure.persistence.mapper.SysUserMapper;
import io.jsonwebtoken.Claims;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.CannotGetJdbcConnectionException;
import org.springframework.mock.web.MockFilterChain;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;

import java.sql.SQLTransientConnectionException;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

class JwtAuthenticationFilterTest {

    @Test
    void returnsRetryableBusyWhenAccountLookupCannotGetConnection() throws Exception {
        JwtTokenService tokenService = mock(JwtTokenService.class);
        SysUserMapper userMapper = mock(SysUserMapper.class);
        Claims claims = mock(Claims.class);
        when(claims.get("userId")).thenReturn(1L);
        when(tokenService.parse("token")).thenReturn(claims);
        when(userMapper.findStateById(1L)).thenThrow(new CannotGetJdbcConnectionException(
                "Failed to obtain JDBC Connection",
                new SQLTransientConnectionException("Connection is not available")));

        JwtAuthenticationFilter filter = new JwtAuthenticationFilter(tokenService, userMapper);
        MockHttpServletRequest request = new MockHttpServletRequest("POST",
                "/api/pre-defense/start/1");
        request.addHeader("Authorization", "Bearer token");
        MockHttpServletResponse response = new MockHttpServletResponse();
        MockFilterChain chain = new MockFilterChain();

        filter.doFilter(request, response, chain);

        assertThat(response.getStatus()).isEqualTo(503);
        assertThat(response.getContentAsString()).contains("TASK_QUOTA_BUSY");
        assertThat(chain.getRequest()).isNull();
    }

    @Test
    void keepsBadTokenUnauthenticatedInsteadOfBusy() throws Exception {
        JwtTokenService tokenService = mock(JwtTokenService.class);
        SysUserMapper userMapper = mock(SysUserMapper.class);
        when(tokenService.parse("bad")).thenThrow(new IllegalArgumentException("invalid token"));

        JwtAuthenticationFilter filter = new JwtAuthenticationFilter(tokenService, userMapper);
        MockHttpServletRequest request = new MockHttpServletRequest("POST",
                "/api/pre-defense/start/1");
        request.addHeader("Authorization", "Bearer bad");
        MockHttpServletResponse response = new MockHttpServletResponse();
        MockFilterChain chain = new MockFilterChain();

        filter.doFilter(request, response, chain);

        assertThat(chain.getRequest()).isNotNull();
        assertThat(response.getStatus()).isEqualTo(200);
    }
}
