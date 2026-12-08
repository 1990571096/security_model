import com.rabbitmq.client.AMQP;
import com.rabbitmq.client.Channel;
import com.rabbitmq.client.Connection;
import com.rabbitmq.client.ConnectionFactory;
import com.rabbitmq.client.Return;
import com.rabbitmq.client.ReturnCallback;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeoutException;

/**
 * Fault-injection helper for M3-02: publishes "the original message" and a
 * "same-round replay with a new messageId" straight to the M3 exchange. The
 * handler reads the business messageId from the JSON payload, so each payload
 * file is published under the messageId it already carries inside its body.
 *
 * Usage:
 *   M3RedeliveryInjector host port vhost user pass exchange routingKey
 *                        msgId1 payloadFile1 [msgId2 payloadFile2 ...]
 */
public final class M3RedeliveryInjector {

    private M3RedeliveryInjector() {
    }

    public static void main(String[] args) throws IOException, TimeoutException {
        if (args.length < 9 || (args.length - 7) % 2 != 0) {
            throw new IllegalArgumentException(
                    "usage: host port vhost user pass exchange routingKey msgId payloadFile ...");
        }
        String host = args[0];
        int port = Integer.parseInt(args[1]);
        String vhost = args[2];
        String user = args[3];
        String pass = args[4];
        String exchange = args[5];
        String routingKey = args[6];

        List<Map<String, Object>> published = new ArrayList<>();
        List<Map<String, Object>> returned = new ArrayList<>();

        ConnectionFactory factory = new ConnectionFactory();
        factory.setHost(host);
        factory.setPort(port);
        factory.setVirtualHost(vhost);
        factory.setUsername(user);
        factory.setPassword(pass);
        try (Connection connection = factory.newConnection("m3-02-injector");
             Channel channel = connection.createChannel()) {
            channel.confirmSelect();
            channel.addReturnListener(new ReturnCallback() {
                @Override
                public void handle(Return returnMessage) {
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("messageId", returnMessage.getProperties().getMessageId());
                    item.put("replyCode", returnMessage.getReplyCode());
                    item.put("replyText", returnMessage.getReplyText());
                    item.put("exchange", returnMessage.getExchange());
                    item.put("routingKey", returnMessage.getRoutingKey());
                    returned.add(item);
                }
            });
            for (int index = 7; index < args.length; index += 2) {
                String messageId = args[index];
                Path payloadFile = Path.of(args[index + 1]);
                byte[] body = Files.readAllBytes(payloadFile);
                AMQP.BasicProperties properties = new AMQP.BasicProperties.Builder()
                        .messageId(messageId)
                        .contentType("application/json")
                        .contentEncoding("UTF-8")
                        .deliveryMode(2)
                        .build();
                channel.basicPublish(exchange, routingKey, true, properties, body);
                channel.waitForConfirmsOrDie(5000);
                Map<String, Object> item = new LinkedHashMap<>();
                item.put("messageId", messageId);
                item.put("bytes", body.length);
                item.put("payloadFile", payloadFile.toString());
                published.add(item);
            }
        }

        Map<String, Object> result = new LinkedHashMap<>();
        result.put("published", published);
        result.put("returned", returned);
        result.put("unroutable", returned.size());
        result.put("publishedCount", published.size());
        System.out.println(toJson(result));
        if (!returned.isEmpty()) {
            System.exit(2);
        }
    }

    private static String toJson(Object value) {
        if (value == null) {
            return "null";
        }
        if (value instanceof String) {
            return "\"" + ((String) value).replace("\\", "\\\\").replace("\"", "\\\"") + "\"";
        }
        if (value instanceof Number || value instanceof Boolean) {
            return value.toString();
        }
        if (value instanceof Map) {
            StringBuilder builder = new StringBuilder("{");
            boolean first = true;
            for (Map.Entry<?, ?> entry : ((Map<?, ?>) value).entrySet()) {
                if (!first) {
                    builder.append(",");
                }
                first = false;
                builder.append(toJson(entry.getKey())).append(":").append(toJson(entry.getValue()));
            }
            return builder.append("}").toString();
        }
        if (value instanceof List) {
            StringBuilder builder = new StringBuilder("[");
            boolean first = true;
            for (Object item : (List<?>) value) {
                if (!first) {
                    builder.append(",");
                }
                first = false;
                builder.append(toJson(item));
            }
            return builder.append("]").toString();
        }
        return "\"" + String.valueOf(value).replace("\\", "\\\\").replace("\"", "\\\"") + "\"";
    }
}
