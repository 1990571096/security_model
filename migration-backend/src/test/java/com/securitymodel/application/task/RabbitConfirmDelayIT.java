package com.securitymodel.application.task;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.amqp.core.Binding;
import org.springframework.amqp.core.BindingBuilder;
import org.springframework.amqp.core.DirectExchange;
import org.springframework.amqp.core.Queue;
import org.springframework.amqp.rabbit.connection.CachingConnectionFactory;
import org.springframework.amqp.rabbit.core.RabbitAdmin;
import org.springframework.amqp.rabbit.core.RabbitTemplate;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.ServerSocket;
import java.net.Socket;
import java.time.LocalDateTime;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicLong;

import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

/**
 * Real Broker + TCP proxy: a publisher confirm that arrives after the configured
 * five second budget must be treated as a failed publish, not as a successful one.
 */
class RabbitConfirmDelayIT {

    private CachingConnectionFactory connectionFactory;
    private RabbitAdmin admin;
    private DelayProxy proxy;
    private String exchange;
    private String queue;

    @BeforeEach
    void setUp() throws IOException {
        assumeTrue(Boolean.parseBoolean(System.getenv().getOrDefault("RABBIT_IT", "false")),
                "RABBIT_IT=true 时才运行真实 RabbitMQ 确认延迟验收");
        int targetPort = Integer.parseInt(System.getenv().getOrDefault("RABBIT_IT_PORT", "5672"));
        String user = System.getenv().getOrDefault("RABBIT_IT_USER", "guest");
        String password = System.getenv().getOrDefault("RABBIT_IT_PASSWORD", "guest");
        String vhost = System.getenv().getOrDefault("RABBIT_IT_VHOST", "/");

        proxy = new DelayProxy("127.0.0.1", targetPort);

        connectionFactory = new CachingConnectionFactory("127.0.0.1", proxy.port());
        connectionFactory.setUsername(user);
        connectionFactory.setPassword(password);
        connectionFactory.setVirtualHost(vhost);
        admin = new RabbitAdmin(connectionFactory);
        String suffix = UUID.randomUUID().toString().replace("-", "");
        exchange = "r4.confirm.exchange." + suffix;
        queue = "r4.confirm.queue." + suffix;
        admin.declareExchange(new DirectExchange(exchange, false, false));
        admin.declareQueue(new Queue(queue, false));
        admin.declareBinding(BindingBuilder.bind(new Queue(queue)).to(new DirectExchange(exchange))
                .with(queue));
    }

    @AfterEach
    void tearDown() {
        if (proxy != null) {
            proxy.delayServerToClientMillis(0);
        }
        if (admin != null) {
            admin.deleteQueue(queue);
            admin.deleteExchange(exchange);
        }
        if (connectionFactory != null) {
            connectionFactory.destroy();
        }
        if (proxy != null) {
            proxy.close();
        }
    }

    @Test
    void confirmDelayedPastBudgetIsReportedAsPublishFailure() {
        RabbitTemplate template = new RabbitTemplate(connectionFactory);
        RabbitDispatchTransport transport = new RabbitDispatchTransport(template, exchange, queue,
                exchange + ".dlx", queue + ".dead", "r4.confirm.retry.", 5000L, 500L);
        DispatchEvent event = new DispatchEvent(DispatchEvent.SCHEMA_VERSION,
                UUID.randomUUID().toString(), DispatchEvent.EVENT_TASK_DISPATCH, 901L,
                "run-confirm-delay", 1, null, 901L, "hash", LocalDateTime.now());

        proxy.delayServerToClientMillis(7000);
        long started = System.nanoTime();
        IllegalStateException error = assertThrows(IllegalStateException.class,
                () -> transport.publish(event, "{\"probe\":\"confirm-delay\"}"));
        long elapsedMs = (System.nanoTime() - started) / 1_000_000;
        assertTrue(error.getMessage().startsWith("RABBIT_PUBLISH_FAILED"),
                "确认超时必须走统一发布失败分支: " + error.getMessage());
        assertTrue(elapsedMs >= 5000,
                "确认延迟 7 秒时，5 秒预算必须已经超时；实际 " + elapsedMs + "ms");
    }

    /** Minimal byte proxy. It delays only server-to-client bytes, after the AMQP handshake. */
    private static final class DelayProxy implements AutoCloseable {
        private final ServerSocket listener;
        private final String targetHost;
        private final int targetPort;
        private final ExecutorService workers = Executors.newCachedThreadPool();
        private final AtomicLong serverToClientDelayMs = new AtomicLong();

        DelayProxy(String targetHost, int targetPort) throws IOException {
            this.targetHost = targetHost;
            this.targetPort = targetPort;
            this.listener = new ServerSocket(0);
            workers.submit(this::acceptLoop);
        }

        int port() {
            return listener.getLocalPort();
        }

        void delayServerToClientMillis(long delayMs) {
            serverToClientDelayMs.set(delayMs);
        }

        private void acceptLoop() {
            while (!listener.isClosed()) {
                try {
                    Socket client = listener.accept();
                    Socket server = new Socket(targetHost, targetPort);
                    workers.submit(() -> copy(client, server, false));
                    workers.submit(() -> copy(server, client, true));
                } catch (IOException ignored) {
                    return;
                }
            }
        }

        private void copy(Socket from, Socket to, boolean serverToClient) {
            try (InputStream input = from.getInputStream(); OutputStream output = to.getOutputStream()) {
                byte[] buffer = new byte[8192];
                int read;
                while ((read = input.read(buffer)) >= 0) {
                    if (serverToClient && serverToClientDelayMs.get() > 0) {
                        try {
                            Thread.sleep(serverToClientDelayMs.get());
                        } catch (InterruptedException interrupted) {
                            Thread.currentThread().interrupt();
                            return;
                        }
                    }
                    output.write(buffer, 0, read);
                    output.flush();
                }
            } catch (IOException ignored) {
                // connection closed by either side
            }
        }

        @Override
        public void close() {
            try {
                listener.close();
            } catch (IOException ignored) {
                // best effort
            }
            workers.shutdownNow();
        }
    }
}
