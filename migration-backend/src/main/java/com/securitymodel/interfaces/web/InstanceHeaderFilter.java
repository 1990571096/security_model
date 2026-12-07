package com.securitymodel.interfaces.web;

import com.securitymodel.infrastructure.config.InstanceIdentity;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

import java.io.IOException;

/** Exposes which API instance served the request; never used for authorization. */
@Component
public class InstanceHeaderFilter extends OncePerRequestFilter {

    public static final String HEADER = "X-Security-Model-Instance";
    private final InstanceIdentity instanceIdentity;

    public InstanceHeaderFilter(InstanceIdentity instanceIdentity) {
        this.instanceIdentity = instanceIdentity;
    }

    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response,
                                    FilterChain filterChain) throws ServletException, IOException {
        response.setHeader(HEADER, instanceIdentity.id());
        filterChain.doFilter(request, response);
    }
}
