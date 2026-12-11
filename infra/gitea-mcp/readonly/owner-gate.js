// Keep Gitea's OAuth grants and repository checks authoritative. The Portal
// app's own confidential client can introspect only grants issued to that app.
const env = process.env;
const resourcePath = "/.well-known/oauth-protected-resource/mcp";
const fileDownloads = {
    actions_run_read: ["download_artifact", "download_job_log"],
    issue_read: ["download_attachment"],
    release_read: ["download_asset"],
};

function reply(r, status, body) {
    r.headersOut["Content-Type"] = "application/json";
    r.headersOut["Cache-Control"] = "no-store";
    r.return(status, JSON.stringify(body));
}

function metadata(r) {
    if (r.method !== "GET" && r.method !== "HEAD") {
        return r.return(405);
    }
    reply(r, 200, {
        resource: "https://" + env.MCP_HOST + "/mcp",
        authorization_servers: [env.MCP_GITEA_ISSUER],
        scopes_supported: env.MCP_GITEA_SCOPES.split(" "),
        bearer_methods_supported: ["header"],
    });
}

function challenge(r, error) {
    r.headersOut["WWW-Authenticate"] =
        'Bearer resource_metadata="https://' + env.MCP_HOST + resourcePath +
        '", scope="' + env.MCP_GITEA_SCOPES + '"' + (error ? ', error="invalid_token"' : "");
    reply(r, 401, {error: "authorization_required"});
}

function accessToken(r) {
    const headers = r.rawHeadersIn.filter((header) => header[0].toLowerCase() === "authorization");
    if (headers.length !== 1) {
        return null;
    }
    const match = /^Bearer ([-\w]+)\.([-\w]+)\.([-\w]+)$/i.exec(headers[0][1]);
    if (!match || match[0].length > 8192) {
        return null;
    }
    try {
        const payload = JSON.parse(Buffer.from(match[2], "base64url").toString());
        // Gitea's introspection also accepts refresh tokens. Inspect the type
        // now, and rely on Gitea to verify this exact JWT and its live grant.
        if (payload.tt === 0 && Number.isFinite(payload.exp) &&
            payload.exp * 1000 > Date.now() && payload.iat * 1000 <= Date.now()) {
            return match[0].slice(7);
        }
    } catch (_) {
        // Malformed credentials receive the same challenge as other invalid tokens.
    }
    return null;
}

function verifiedGrant(grant) {
    return grant.active === true &&
        grant.sub === env.MCP_GITEA_OWNER_ID &&
        grant.iss === env.MCP_GITEA_ISSUER &&
        Array.isArray(grant.aud) && grant.aud.length === 1 && grant.aud[0] === env.MCP_GITEA_CLIENT_ID &&
        typeof grant.scope === "string" &&
        grant.scope.split(/\s+/).sort().join(" ") === env.MCP_GITEA_SCOPES.split(" ").sort().join(" ");
}

function object(value) {
    return value !== null && typeof value === "object" && !Array.isArray(value);
}

function permittedCall(tool, args) {
    if (Object.prototype.hasOwnProperty.call(args, "output_path") ||
        (Object.prototype.hasOwnProperty.call(fileDownloads, tool) && fileDownloads[tool].includes(args.method))) {
        return false;
    }
    if (tool === "repo_write" && !["create", "fork", "update"].includes(args.method)) {
        return false;
    }
    if (tool === "pull_request_write" && (args.force_merge === true || args.merge_when_checks_succeed === true)) {
        return false;
    }
    return true;
}

function mcpPost(r) {
    let message;
    try {
        message = JSON.parse(r.requestText);
    } catch (_) {
        return r.return(400);
    }
    if (!object(message) || message.jsonrpc !== "2.0" || typeof message.method !== "string") {
        return r.return(400);
    }
    let params = message.params;
    if (message.method === "tools/call") {
        if (!object(params) || typeof params.name !== "string" ||
            (params.arguments !== undefined && !object(params.arguments))) {
            return r.return(400);
        }
        if (/^[a-z_]{1,80}$/.test(params.name)) {
            r.variables.mcp_tool = params.name;
        }
        if (!permittedCall(params.name, params.arguments || {})) {
            r.variables.mcp_gate_result = "operation_denied";
            return reply(r, 403, {error: "operation_outside_mcp_policy"});
        }
        // Match the exact fields checked here to the fields decoded by Go.
        params = {name: params.name, arguments: params.arguments, _meta: params._meta};
    }
    r.variables.mcp_validated_body = JSON.stringify({
        jsonrpc: "2.0", id: message.id, method: message.method, params: params,
    });
    r.internalRedirect("@mcp_post");
}

async function authorize(r) {
    if (!["GET", "HEAD", "POST", "DELETE"].includes(r.method)) {
        return r.return(405);
    }
    const token = accessToken(r);
    if (!token) {
        return challenge(r, Boolean(r.headersIn.Authorization));
    }
    if (!/^[1-9][0-9]*$/.test(env.MCP_GITEA_OWNER_ID || "") ||
        !env.MCP_GITEA_CLIENT_ID || !env.MCP_GITEA_CLIENT_SECRET) {
        return reply(r, 503, {error: "owner_authorization_unavailable"});
    }

    let grant;
    try {
        const credentials = Buffer.from(encodeURIComponent(env.MCP_GITEA_CLIENT_ID) + ":" +
            encodeURIComponent(env.MCP_GITEA_CLIENT_SECRET)).toString("base64");
        // Gitea's web middleware treats a form field named "token" as a
        // user credential. The introspection handler reads the JSON body.
        const response = await ngx.fetch(env.MCP_GITEA_ISSUER + "/login/oauth/introspect", {
            method: "POST",
            headers: {Authorization: "Basic " + credentials, "Content-Type": "application/json"},
            body: JSON.stringify({token}),
        });
        if (response.status === 200) {
            grant = await response.json();
        }
    } catch (_) {
        // Keep tokens, credentials and Gitea response data out of proxy logs.
    }
    if (!object(grant)) {
        return reply(r, 503, {error: "owner_authorization_unavailable"});
    }
    if (grant.active !== true) {
        return challenge(r, true);
    }
    if (!verifiedGrant(grant)) {
        r.variables.mcp_gate_result = "grant_denied";
        return reply(r, 403, {error: "owner_grant_required"});
    }

    r.variables.mcp_gate_result = "owner_grant";
    if (r.method === "POST") {
        return mcpPost(r);
    }
    r.internalRedirect("@mcp_native");
}

export default {authorize, metadata};
