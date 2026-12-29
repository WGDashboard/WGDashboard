<script setup>
import {computed, defineAsyncComponent, onMounted, ref} from "vue";
import {fetchGet, getUrl} from "@/utilities/fetch.js";
import LocaleText from "@/components/text/localeText.vue";
import {GetLocale} from "@/utilities/locale.js";
import {createPolicyTarget} from "@/components/networkPolicy/policyTarget.js";
import {groupRules, portLabel} from "@/components/networkPolicy/portGroups.js";
import {DashboardConfigurationStore} from "@/stores/DashboardConfigurationStore.js";

const NetworkPolicyModal = defineAsyncComponent(() => import("@/components/networkPolicy/networkPolicyModal.vue"));

const loading = ref(true);
const error = ref("");
const syncing = ref(false);
const syncError = ref("");
const syncSuccess = ref(false);
const rows = ref([]);
const runtime = ref({status: "not_applicable"});
const selectedTarget = ref(null);
const policyModalOpen = ref(false);
const statusFilter = ref("all");
const configurationFilter = ref("all");
const search = ref("");
const expandedRows = ref(new Set());
const MAX_TARGET_LINES = 2;

const statusOrder = ["managed", "unmanaged", "disabled", "ineligible", "restricted", "orphaned"];
const statusKeys = {
	managed: "Policy in effect",
	unmanaged: "Unmanaged",
	disabled: "Disabled",
	ineligible: "Ineligible",
	restricted: "Access Restricted",
	orphaned: "Orphaned"
};

const runtimeClass = computed(() => ({in_sync: "alert-success", out_of_sync: "alert-danger", unavailable: "alert-warning"}[runtime.value.status]));
const runtimeMessage = computed(() => ({
	in_sync: "nftables rules are in sync",
	out_of_sync: "nftables rules do not match the active policies",
	unavailable: "nftables state could not be verified"
}[runtime.value.status]));
const inSyncMessage = "Rules are active · consistent with the policy";
const showRuntimeAlert = computed(() => runtime.value.status && runtime.value.status !== "in_sync" && runtimeMessage.value);

const runtimeSyncHeaders = () => {
	const headers = {"Content-Type": "application/json"};
	const crossServer = DashboardConfigurationStore().getActiveCrossServer();
	if (crossServer){
		headers["wg-dashboard-apikey"] = crossServer.apiKey;
		if (crossServer.headers){
			for (const header of Object.values(crossServer.headers)){
				if (header.key && header.value && !Object.prototype.hasOwnProperty.call(headers, header.key)){
					headers[header.key] = header.value;
				}
			}
		}
	}
	return headers;
};

const loadOverview = async (clearRuntimeFeedback = true) => {
	loading.value = true;
	error.value = "";
	if (clearRuntimeFeedback){
		syncError.value = "";
		syncSuccess.value = false;
	}
	let loaded = false;
	await fetchGet("/api/networkPolicy/overview", {}, (res) => {
		if (res.status){
			rows.value = res.data?.rows || [];
			runtime.value = res.data?.runtime || {status: "not_applicable"};
			loaded = true;
		}else{
			error.value = res.message || GetLocale("Failed");
		}
		loading.value = false;
	});
	loading.value = false;
	return loaded;
};

onMounted(loadOverview);

const configurations = computed(() => [...new Set(rows.value.map(row => row.configuration_name))].sort());
const summary = computed(() => Object.fromEntries(statusOrder.map(status => [
	status,
	rows.value.filter(row => row.policy_status === status).length
])));
const filteredRows = computed(() => {
	const term = search.value.trim().toLowerCase();
	return rows.value.filter(row => {
		const matchesStatus = statusFilter.value === "all" || row.policy_status === statusFilter.value;
		const matchesConfiguration = configurationFilter.value === "all" || row.configuration_name === configurationFilter.value;
		const haystack = [row.configuration_name, row.peer_name, row.tunnel_address, row.allowed_ip, row.peer_public_key]
			.join(" ").toLowerCase();
		return matchesStatus && matchesConfiguration && (!term || haystack.includes(term));
	});
});
const filterActive = computed(() => search.value.trim() !== "" || statusFilter.value !== "all" || configurationFilter.value !== "all");

const resetFilters = () => {
	search.value = "";
	statusFilter.value = "all";
	configurationFilter.value = "all";
};

const statusLabel = (status) => GetLocale(statusKeys[status] || status);
const pad2 = (value) => String(value).padStart(2, "0");
const formatDate = (value) => {
	if (!value) return "-";
	const date = new Date(String(value).replace(" ", "T") + "Z");
	if (Number.isNaN(date.getTime())) return value;
	return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
};
const dayStart = (date) => new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
const formatRelative = (value) => {
	if (!value) return "-";
	const date = new Date(String(value).replace(" ", "T") + "Z");
	if (Number.isNaN(date.getTime())) return value;
	const days = Math.round((dayStart(new Date()) - dayStart(date)) / 86400000);
	const hhmm = `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
	if (days === 0) return `${GetLocale("Today")} ${hhmm}`;
	if (days === 1) return `${GetLocale("Yesterday")} ${hhmm}`;
	return `${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${hhmm}`;
};

const protocolOrder = {tcp: 0, udp: 1, icmp: 2};
const protocolSort = (left, right) => (protocolOrder[left.protocol] ?? 9) - (protocolOrder[right.protocol] ?? 9);
const formatPortList = (ports) => {
	const labels = ports.map(portLabel);
	if (labels.length <= 3) return labels.join(",");
	return `${labels.slice(0, 3).join(",")}…+${labels.length - 3}`;
};
const destinationLines = (row) => {
	const groups = groupRules(row.rules || []);
	const byDestination = new Map();
	for (const group of groups){
		const destination = group.destination || "-";
		if (!byDestination.has(destination)) byDestination.set(destination, {destination, groups: []});
		byDestination.get(destination).groups.push(group);
	}
	return [...byDestination.values()].map(({destination, groups: destinationGroups}) => {
		const nonIcmp = destinationGroups.filter(group => group.protocol !== "icmp").sort(protocolSort);
		const icmp = destinationGroups.filter(group => group.protocol === "icmp");
		const summary = [];
		if (nonIcmp.length){
			const allPorts = nonIcmp.filter(group => group.allPorts);
			if (allPorts.length){
				summary.push(`${allPorts.map(group => group.protocol.toUpperCase()).join(" · ")} ${GetLocale("All ports (compact)")}`);
			}
			for (const group of nonIcmp.filter(group => !group.allPorts)){
				if (!group.ports.length) continue;
				summary.push(`${group.protocol.toUpperCase()} ${formatPortList(group.ports)}`);
			}
		}else if (icmp.length){
			summary.push("ICMP");
		}
		return {destination, summary};
	});
};
const emptyTargetLabel = (row) => row.policy_status === "managed"
	? GetLocale("No destination is allowed. Applying this policy denies all forwarded traffic for this Peer.")
	: GetLocale("No target configured");
const visibleTargets = (row) => destinationLines(row).slice(0, MAX_TARGET_LINES);
const hiddenTargetCount = (row) => Math.max(0, destinationLines(row).length - MAX_TARGET_LINES);
const rowKey = (row) => `${row.configuration_name}-${row.peer_public_key}-${row.tunnel_address}`;
const isTargetExpanded = (row) => expandedRows.value.has(rowKey(row));
const toggleTargetExpand = (row) => {
	const next = new Set(expandedRows.value);
	const key = rowKey(row);
	if (next.has(key)) next.delete(key); else next.add(key);
	expandedRows.value = next;
};

const canOpenPolicy = (row) => row.peer_present && row.eligible;
const peerTunnelAddresses = (row) => rows.value
	.filter(candidate => candidate.peer_present
		&& candidate.eligible
		&& candidate.configuration_name === row.configuration_name
		&& candidate.peer_public_key === row.peer_public_key)
	.map(candidate => candidate.tunnel_address)
	.filter(Boolean);
const openPolicy = (row) => {
	if (!canOpenPolicy(row)) return;
	selectedTarget.value = createPolicyTarget({
		peer: row,
		configurationName: row.configuration_name,
		tunnelAddress: row.tunnel_address,
		tunnelAddresses: peerTunnelAddresses(row)
	});
	policyModalOpen.value = true;
};
const closePolicy = async () => {
	policyModalOpen.value = false;
	await loadOverview();
};

const syncRuntime = async () => {
	if (runtime.value.status !== "out_of_sync" || syncing.value) return;
	syncing.value = true;
	syncError.value = "";
	syncSuccess.value = false;
	try {
		const response = await fetch(getUrl("/api/networkPolicy/sync"), {
			method: "POST",
			headers: runtimeSyncHeaders(),
			credentials: "same-origin",
			body: JSON.stringify({})
		});
		let result;
		try {
			result = await response.json();
		}catch (_error){
			result = null;
		}
		if (!response.ok || result?.status !== true || result.data?.status !== "in_sync"){
			throw new Error(result?.message || GetLocale("Unable to synchronize nftables rules"));
		}
		if (!await loadOverview(false)){
			throw new Error(GetLocale("Unable to refresh network policy status"));
		}
		syncSuccess.value = true;
	}catch (requestError){
		syncError.value = requestError instanceof Error
			? requestError.message
			: GetLocale("Unable to synchronize nftables rules");
	}finally {
		syncing.value = false;
	}
};
</script>

<template>
	<div class="container-fluid network-policy-overview pb-4">
		<div class="d-flex flex-column flex-md-row align-items-md-center gap-3 mb-4">
			<div>
				<h2 class="mb-1"><i class="bi bi-shield-lock me-2"></i><LocaleText t="Network policy overview" /></h2>
				<p class="text-muted mb-0"><LocaleText t="Review forwarding access rules for every Peer" /></p>
			</div>
			<div class="ms-md-auto d-flex align-items-center gap-2 flex-wrap">
				<span v-if="runtime.status === 'in_sync'" class="policy-sync-pill" role="status" :title="GetLocale(inSyncMessage)">
					<i class="bi bi-shield-check"></i><LocaleText :t="inSyncMessage" />
				</span>
				<button class="btn btn-outline-secondary" type="button" :disabled="loading || syncing" :title="GetLocale('Refresh')" @click="loadOverview()">
					<i :class="['bi bi-arrow-clockwise', {spin: loading || syncing}]"></i>
					<span class="ms-2"><LocaleText t="Refresh" /></span>
				</button>
			</div>
		</div>

		<div class="row g-2 mb-3">
			<div v-for="status in statusOrder" :key="status" class="col-6 col-md">
				<button class="summary-button w-100 text-start" :class="{active: statusFilter === status, 'summary-empty': !(summary[status] || 0)}" type="button" :aria-pressed="statusFilter === status" @click="statusFilter = statusFilter === status ? 'all' : status">
					<span class="small text-muted"><LocaleText :t="statusKeys[status]" /></span>
					<strong class="d-block fs-4">{{ summary[status] || 0 }}</strong>
				</button>
			</div>
		</div>
		<div v-if="showRuntimeAlert" class="alert py-2 small d-flex flex-wrap align-items-center gap-2" :class="runtimeClass" role="status" aria-live="polite">
			<i :class="runtime.status === 'out_of_sync' ? 'bi bi-shield-exclamation' : 'bi bi-shield-exclamation'"></i>
			<span><LocaleText :t="runtimeMessage" /></span>
			<button v-if="runtime.status === 'out_of_sync'" class="btn btn-sm btn-danger ms-auto" type="button" :disabled="loading || syncing" @click="syncRuntime">
				<span v-if="syncing" class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span>
				<i v-else class="bi bi-arrow-repeat me-1"></i>
				<LocaleText :t="syncing ? 'Syncing nftables rules...' : 'Sync nftables rules'" />
			</button>
		</div>
		<div v-if="syncSuccess" class="alert alert-success py-2 small d-flex align-items-center gap-2" role="status" aria-live="polite">
			<i class="bi bi-check-circle"></i>
			<span><LocaleText t="nftables rules synchronized successfully" /></span>
		</div>
		<div v-if="syncError" class="alert alert-danger py-2 small d-flex align-items-center gap-2" role="alert">
			<i class="bi bi-exclamation-triangle"></i>
			<span><LocaleText t="Runtime synchronization failed" />: {{ syncError }}</span>
		</div>

		<div class="toolbar border-top border-bottom py-3 mb-3 d-flex flex-column flex-lg-row gap-2 align-items-lg-center">
			<div class="input-group input-group-sm search-control">
				<span class="input-group-text"><i class="bi bi-search"></i></span>
				<input v-model="search" class="form-control" type="search" :placeholder="GetLocale('Search Peers by name, key, or address')">
			</div>
			<select v-model="configurationFilter" class="form-select form-select-sm" :aria-label="GetLocale('All configurations')">
				<option value="all"><LocaleText t="All configurations" /></option>
				<option v-for="configuration in configurations" :key="configuration" :value="configuration">{{ configuration }}</option>
			</select>
			<select v-model="statusFilter" class="form-select form-select-sm" :aria-label="GetLocale('All policy states')">
				<option value="all"><LocaleText t="All policy states" /></option>
				<option v-for="status in statusOrder" :key="status" :value="status"><LocaleText :t="statusKeys[status]" /></option>
			</select>
			<button v-if="filterActive" type="button" class="btn btn-link btn-sm text-decoration-none ms-lg-auto" @click="resetFilters"><LocaleText t="Reset filters" /></button>
		</div>

		<div v-if="error" class="alert alert-danger">{{ error }}</div>
		<div v-else class="table-responsive border rounded-3 policy-table-wrap">
			<table class="table table-hover align-middle mb-0 policy-table">
				<thead>
					<tr>
						<th><LocaleText t="Peer" /></th>
						<th><LocaleText t="Configuration" /> · <LocaleText t="Tunnel address" /></th>
						<th><LocaleText t="Status" /></th>
						<th><LocaleText t="Allowed destinations" />（<LocaleText t="includes ICMP" />）</th>
						<th><LocaleText t="Last applied (table)" /></th>
						<th class="text-end"><LocaleText t="Actions" /></th>
					</tr>
				</thead>
				<tbody v-if="loading">
					<tr><td colspan="6" class="text-center py-5"><span class="spinner-border spinner-border-sm me-2"></span><LocaleText t="Loading..." /></td></tr>
				</tbody>
				<tbody v-else-if="filteredRows.length">
					<template v-for="row in filteredRows" :key="rowKey(row)">
						<tr>
							<td>
								<strong>{{ row.peer_name || row.peer_public_key.slice(0, 12) }}</strong>
								<div class="small text-muted font-monospace">{{ row.peer_public_key.slice(0, 18) }}...</div>
							</td>
							<td>
								<span class="policy-address-line">
									<samp>{{ row.configuration_name }}</samp>
									<span class="text-muted mx-1">·</span>
									<code v-if="row.tunnel_address">{{ row.tunnel_address }}</code>
									<span v-else class="small text-muted"><LocaleText t="Single-host tunnel address is required" /></span>
								</span>
							</td>
							<td>
								<span class="policy-state-inline">
									<span class="policy-state-dot" :class="'policy-dot-' + row.policy_status"></span>
									{{ statusLabel(row.policy_status) }}
								</span>
								<div v-if="row.policy_status === 'orphaned'" class="small text-danger mt-1"><LocaleText t="No current Peer binding exists for this policy" /></div>
								<div v-else-if="row.policy_status === 'restricted' && row.version" class="small text-muted mt-1"><LocaleText t="Peer access is restricted; its policy is kept and applies again after access is restored" /></div>
								<div v-else-if="row.last_apply_status === 'failed'" class="small text-danger mt-1"><LocaleText t="Failed" /></div>
							</td>
							<td class="policy-target-cell">
								<template v-if="destinationLines(row).length">
									<div v-for="(line, index) in visibleTargets(row)" :key="index" class="policy-target-line">
										<span class="policy-target-dest">{{ line.destination }}</span>
										<span class="policy-target-proto">{{ line.summary.join(" · ") }}</span>
									</div>
									<button v-if="hiddenTargetCount(row) > 0 && !isTargetExpanded(row)" type="button" class="btn btn-link btn-sm p-0 policy-target-toggle" @click="toggleTargetExpand(row)">
										＋{{ hiddenTargetCount(row) }} <LocaleText t="targets" /> · <LocaleText t="Expand" /> ▾
									</button>
									<button v-else-if="isTargetExpanded(row)" type="button" class="btn btn-link btn-sm p-0 policy-target-toggle" @click="toggleTargetExpand(row)">
										<LocaleText t="Collapse" /> ▴
									</button>
								</template>
								<span v-else class="small text-muted">{{ emptyTargetLabel(row) }}</span>
							</td>
							<td class="small text-muted text-nowrap" :title="formatDate(row.last_apply_at || row.updated_at)">{{ formatRelative(row.last_apply_at || row.updated_at) }}</td>
							<td class="text-end">
								<button class="btn btn-sm btn-outline-primary text-nowrap" type="button" :disabled="!canOpenPolicy(row)" :title="canOpenPolicy(row) ? GetLocale('Configure policy') : GetLocale('Single-host tunnel address is required')" @click="openPolicy(row)">
									<i class="bi bi-shield-lock me-1"></i><LocaleText t="Configure policy" />
								</button>
							</td>
						</tr>
						<tr v-if="isTargetExpanded(row)" class="policy-target-expand-row">
							<td colspan="6">
								<div class="policy-target-expand-panel">
									<div class="d-flex align-items-center gap-2 mb-2">
										<span class="small text-muted"><LocaleText t="All targets" />（{{ destinationLines(row).length }}） · {{ row.peer_name || row.peer_public_key.slice(0, 12) }}</span>
										<button type="button" class="btn btn-link btn-sm p-0 ms-auto" @click="toggleTargetExpand(row)"><LocaleText t="Collapse" /> ▴</button>
									</div>
									<div class="policy-target-expand-grid">
										<div v-for="(line, index) in destinationLines(row)" :key="index" class="policy-target-line">
											<span class="policy-target-dest">{{ line.destination }}</span>
											<span class="policy-target-proto">{{ line.summary.join(" · ") }}</span>
										</div>
									</div>
								</div>
							</td>
						</tr>
					</template>
				</tbody>
				<tbody v-else>
					<tr><td colspan="6" class="text-center text-muted py-5"><LocaleText t="No Peer matches the current filters" /></td></tr>
				</tbody>
			</table>
		</div>
	</div>

	<NetworkPolicyModal v-if="policyModalOpen && selectedTarget" :target="selectedTarget" @changed="loadOverview" @close="closePolicy" />
</template>

<style scoped>
.network-policy-overview { max-width: 1600px; }
.network-policy-overview h2 { color: var(--bs-emphasis-color); }
.policy-sync-pill { display: inline-flex; align-items: center; gap: 0.4rem; padding: 0.3rem 0.7rem; border: 1px solid var(--bs-success-border-subtle); border-radius: 999px; background: var(--bs-success-bg-subtle); color: var(--bs-success-text-emphasis); font-size: 0.78rem; white-space: nowrap; }
.summary-button { border: 1px solid var(--bs-border-color); border-radius: 8px; background: var(--bs-body-bg); padding: 0.7rem 0.8rem; }
.summary-button:hover, .summary-button.active { border-color: var(--bs-primary); background: var(--bs-primary-bg-subtle); }
.summary-button.summary-empty strong { color: var(--bs-secondary-color); font-weight: 500; }
.toolbar select { max-width: 220px; }
.search-control { max-width: 420px; }
.policy-table-wrap { overflow-x: auto; }
.policy-table thead th { background: var(--bs-tertiary-bg) !important; color: var(--bs-secondary-color); font-size: 0.78rem; font-weight: 600; white-space: nowrap; border-bottom-color: var(--bs-border-color); }
.policy-address-line { display: inline-flex; align-items: center; gap: 0.15rem; white-space: nowrap; font-size: 0.82rem; }
.policy-address-line code { color: var(--bs-link-color); }
.policy-state-inline { display: inline-flex; align-items: center; gap: 0.4rem; white-space: nowrap; font-size: 0.86rem; }
.policy-state-dot { display: inline-block; width: 0.55rem; height: 0.55rem; border-radius: 50%; background: var(--bs-secondary-color); flex: 0 0 auto; }
.policy-dot-managed { background: var(--bs-success); }
.policy-dot-disabled { background: var(--bs-warning); }
.policy-dot-restricted { background: var(--bs-info); }
.policy-dot-orphaned { background: var(--bs-danger); }
.policy-target-cell { min-width: 300px; }
.policy-target-line { display: flex; align-items: baseline; gap: 0.8rem; line-height: 1.6; }
.policy-target-dest { flex: 0 0 auto; min-width: 8.6rem; max-width: 12rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--bs-link-color); font-family: var(--bs-font-monospace); font-size: 0.78rem; }
.policy-target-proto { min-width: 0; color: var(--bs-body-color); font-size: 0.8rem; }
.policy-target-toggle { font-size: 0.78rem; text-decoration: none; white-space: nowrap; }
.policy-target-expand-row > td { background: var(--bs-tertiary-bg) !important; padding: 0.6rem 0.9rem 0.85rem !important; border-top: 0 !important; }
.policy-target-expand-panel .btn-link { font-size: 0.78rem; text-decoration: none; }
.policy-target-expand-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 2rem; row-gap: 0.25rem; max-height: 200px; overflow-y: auto; padding-right: 0.25rem; }
.spin { display: inline-block; animation: spin 0.8s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
@media (max-width: 992px) { .toolbar select, .search-control { max-width: none; width: 100%; } }
@media (max-width: 768px) { .policy-target-expand-grid { grid-template-columns: 1fr; } }
@media (prefers-reduced-motion: reduce) { .spin { animation: none; } }
</style>
