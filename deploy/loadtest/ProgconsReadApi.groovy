import static net.grinder.script.Grinder.grinder

import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import java.security.MessageDigest
import java.time.Instant
import java.time.LocalDate
import java.util.concurrent.atomic.AtomicInteger
import java.util.regex.Pattern
import net.grinder.script.GTest
import net.grinder.scriptengine.groovy.junit.GrinderRunner
import net.grinder.scriptengine.groovy.junit.annotation.BeforeProcess
import net.grinder.scriptengine.groovy.junit.annotation.BeforeThread
import org.apache.hc.core5.http2.HttpVersionPolicy
import org.junit.Test
import org.junit.runner.RunWith
import org.ngrinder.http.HTTPRequest
import org.ngrinder.http.HTTPRequestControl
import org.ngrinder.http.HTTPResponse

// One agent, one process. Upload the unchanged shared plan as resources/workload.json.
// Instrument only HTTP wrappers: pacing, skipped slots and idle loops are not HTTP tests.
@RunWith(GrinderRunner)
class ProgconsReadApi {
    static Map plan
    static long startNanos
    static String startedUtc
    static AtomicInteger cursor = new AtomicInteger()
    static AtomicInteger active = new AtomicInteger()
    static AtomicInteger completed = new AtomicInteger()
    static final Object lock = new Object()
    static int peak = 0
    static Map<String, GTest> tests = [:]
    HTTPRequest request
    Object lastStatus
    int lastSize

    @BeforeProcess
    static void prepare() {
        assert grinder.properties.getInt("grinder.agents", 1) == 1: "Use exactly one agent"
        assert grinder.properties.getInt("grinder.processes", 1) == 1: "Use exactly one process"
        assert grinder.properties.getInt("grinder.threads", 1) in 1..500
        File file = new File("resources/workload.json")
        byte[] raw = file.bytes
        plan = new JsonSlurper().parseText(new String(raw, "UTF-8")) as Map
        validate(plan)
        // HTTPRequest's static initializer registers HTTP plug-in statistics.
        // This must run in process context before any worker constructs a client.
        // Class initialization preserves one independent HTTPRequest per thread.
        Class.forName("org.ngrinder.http.HTTPRequest", true, ProgconsReadApi.classLoader)
        cursor.set(0); active.set(0); completed.set(0); peak = 0
        HTTPRequestControl.setConnectionTimeout((long) (plan.timeout_seconds * 1000))
        HTTPRequestControl.setSocketTimeout((long) (plan.timeout_seconds * 1000))
        // Uninstrumented single preflight, excluded from request samples.
        // BeforeProcess has no per-thread HTTP plugin statistics context yet.
        HttpURLConnection probe = new URL(plan.origin + plan.preflight_path).openConnection() as HttpURLConnection
        probe.instanceFollowRedirects = false
        probe.connectTimeout = (int) (plan.timeout_seconds * 1000)
        probe.readTimeout = (int) (plan.timeout_seconds * 1000)
        plan.headers.each { key, value -> probe.setRequestProperty(key as String, value as String) }
        int code
        try {
            code = probe.responseCode
            InputStream body = code < 400 ? probe.inputStream : probe.errorStream
            if (body != null) {
                try {
                    byte[] buffer = new byte[8192]
                    while (body.read(buffer) != -1) { /* consume without retaining the payload */ }
                } finally { body.close() }
            }
        } finally { probe.disconnect() }
        assert code == 200: "Home preflight failed"
        ["home", "topic", "opinion", "home-baseline", "home-diverse-key"].eachWithIndex { route, i ->
            tests[route] = new GTest(i + 1, route)
        }
        startNanos = System.nanoTime() + (long) (plan.startup_seconds * 1_000_000_000L)
        startedUtc = Instant.now().plusMillis((long) (plan.startup_seconds * 1000)).toString()
        String digest = MessageDigest.getInstance("SHA-256").digest(raw).encodeHex().toString()
        grinder.logger.info("PROGCONS_META " + JsonOutput.toJson([
            engine: "ngrinder", adapter_revision: "2026-10-16.4",
            http_plugin_initialization: "before-process",
            plan_id: plan.plan_id, plan_file_sha256: digest,
            started_at_utc: startedUtc, users_limit: grinder.properties.getInt("grinder.threads", 1),
            preflight_excluded: true, preflight_warms_home: true, max_lag_ms: plan.max_lag_ms,
            headers: plan.headers, java_version: System.getProperty("java.version")]))
    }

    static void validate(Map p) {
        assert p.schema == 1 && p.runner_version == "2026-10-16.2"
        assert p.workload in ["mixed", "cache-pressure"]
        assert p.plan_id ==~ /[0-9a-f]{64}/
        URI base = new URI(p.base_url as String)
        assert base.scheme in ["http", "https"] && base.host
        assert !base.userInfo && !base.query && !base.fragment
        assert base.port == -1 || base.port in 1..65535
        String prefix = (base.path ?: "").replaceAll('/+$', '')
        assert !prefix.contains("%") && !prefix.contains("\\") && !prefix.find(/\s/)
        assert !prefix.split('/').any { it in [".", ".."] }
        assert p.origin == base.scheme + "://" + base.rawAuthority
        LocalDate.parse(p.briefing_date as String)
        assert p.headers == ["Accept": "application/json", "Accept-Encoding": "identity",
                             "User-Agent": "progcons-loadtest/2026-10-16.2"]
        assert p.duration_seconds >= 1 && p.duration_seconds <= 3600
        assert p.startup_seconds >= 1 && p.startup_seconds <= 30
        assert p.timeout_seconds >= 0.1 && p.timeout_seconds <= 120
        assert p.max_lag_ms >= 0 && p.max_lag_ms <= 1000
        assert p.requests.size() in 1..100000
        assert p.preflight_path == prefix + "/home?briefing_date=" + p.briefing_date +
            "&top_limit=5&category_limit=100&ready_only=true"
        double last = -1
        p.requests.eachWithIndex { row, i ->
            double at = row.planned_seconds as double
            assert row.request == i && Double.isFinite(at) && at >= 0 && at >= last && at < p.duration_seconds
            last = at
            assert row.phase in (p.workload == "mixed" ? ["steady"] : ["warmup", "pressure", "recovery"])
            String path = row.path as String
            if (row.route in ["home", "home-baseline", "home-diverse-key"]) {
                URI uri = new URI(path)
                assert !uri.authority && !uri.fragment && uri.path == prefix + "/home"
                def pairs = uri.rawQuery.split('&').collect { it.split('=', 2) }
                assert pairs.size() == 4 && pairs.every { it.size() == 2 }
                Map q = pairs.collectEntries { [(it[0]): it[1]] }
                assert q.keySet() == ["briefing_date", "top_limit", "category_limit", "ready_only"] as Set
                assert q.briefing_date == p.briefing_date && q.ready_only == "true"
                assert q.top_limit.toInteger() in 1..20
                assert q.category_limit.toInteger() in 1..100
            } else {
                assert row.route in ["topic", "opinion"]
                String regex = Pattern.quote(prefix) + '/topics/[1-9][0-9]*' +
                    (row.route == "opinion" ? '/opinion-analysis' : '')
                assert path.matches(regex)
            }
        }
    }

    @BeforeThread
    void threadSetup() {
        request = new HTTPRequest()
        request.setHeaders(plan.headers as Map<String, String>)
        request.setVersionPolicy(HttpVersionPolicy.FORCE_HTTP_1)
        ["home": "home", "topic": "topic", "opinion": "opinion",
         "home-baseline": "baseline", "home-diverse-key": "diverse"].each { route, method ->
            tests[route].record(this, method)
        }
        grinder.statistics.delayReports = true
    }

    HTTPResponse checkedGet(String url) {
        HTTPResponse response = request.GET(url)
        lastStatus = response.statusCode
        lastSize = response.bodyBytes.length
        assert response.statusCode == 200
        return response
    }

    HTTPResponse home(String url) { checkedGet(url) }
    HTTPResponse topic(String url) { checkedGet(url) }
    HTTPResponse opinion(String url) { checkedGet(url) }
    HTTPResponse baseline(String url) { checkedGet(url) }
    HTTPResponse diverse(String url) { checkedGet(url) }

    static double elapsed() { (System.nanoTime() - startNanos) / 1_000_000_000d }

    static void record(Map row) {
        // One JSON object per log line; no response body or exception message exported.
        grinder.logger.info("PROGCONS_EVENT " + JsonOutput.toJson(row))
        if (completed.incrementAndGet() == plan.requests.size()) {
            grinder.logger.info("PROGCONS_END " + JsonOutput.toJson([
                elapsed_seconds: elapsed(), recorded_requests: completed.get(), max_in_flight: peak]))
        }
    }

    @Test
    void nextRequest() {
        int index = cursor.getAndIncrement()
        if (index >= plan.requests.size()) {
            Thread.sleep(100) // No GTest instrumentation here: no fake HTTP samples.
            return
        }
        Map spec = plan.requests[index] as Map
        long due = startNanos + (long) (spec.planned_seconds * 1_000_000_000L)
        while (System.nanoTime() < due) {
            long remaining = due - System.nanoTime()
            Thread.sleep(Math.max(1L, (long) (remaining / 1_000_000L)))
        }
        double began = elapsed()
        Map row = [timestamp_utc: Instant.now().toString(), request: spec.request,
            phase: spec.phase, route: spec.route, cache_variant: spec.cache_variant,
            planned_seconds: spec.planned_seconds, elapsed_start_seconds: began,
            arrival_lag_ms: Math.max(0d, (began - (double) spec.planned_seconds) * 1000d)]
        if (row.arrival_lag_ms > plan.max_lag_ms) {
            row.putAll([status: "skipped-late", elapsed_end_seconds: elapsed(), latency_ms: 0, response_body_bytes: 0])
            record(row)
            return
        }
        int running = active.incrementAndGet()
        synchronized (lock) { peak = Math.max(peak, running) }
        lastStatus = "cancelled"; lastSize = 0
        try {
            String url = plan.origin + spec.path
            switch (spec.route) {
                case "home": home(url); break
                case "topic": topic(url); break
                case "opinion": opinion(url); break
                case "home-baseline": baseline(url); break
                case "home-diverse-key": diverse(url); break
            }
        } catch (Exception ex) {
            Throwable cause = ex
            while (cause.cause && cause.cause != cause) { cause = cause.cause }
            lastStatus = cause instanceof InterruptedException ? "cancelled" : cause.class.simpleName
            throw ex
        } finally {
            double ended = elapsed()
            active.decrementAndGet()
            row.putAll([status: lastStatus, elapsed_end_seconds: ended,
                latency_ms: (ended - began) * 1000d, response_body_bytes: lastSize])
            record(row)
        }
    }
}
