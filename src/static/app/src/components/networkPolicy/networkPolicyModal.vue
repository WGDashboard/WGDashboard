<script>
import {fetchGet, fetchPost} from "@/utilities/fetch.js";
import {DashboardConfigurationStore} from "@/stores/DashboardConfigurationStore.js";
import LocaleText from "@/components/text/localeText.vue";
import {GetLocale} from "@/utilities/locale.js";
import {
	emptyPort,
	emptyPortGroup,
	flattenGroups,
	groupRules,
	portLabel,
	validatePolicyGroups
} from "@/components/networkPolicy/portGroups.js";
// The save-flow predicates live in policyFlow.js, where node:test can reach them without a
// browser. They are imported under describe* aliases so the computed names used by the template
// stay unchanged.
import {
	canReviewPolicy,
	canSubmitPolicyChange,
	previewConfirmationHint as describePreviewConfirmationHint,
	primaryAction,
	policyState as describePolicyState,
	policyStateClass as describePolicyStateClass,
	policyStateIcon as describePolicyStateIcon,
	reviewConfirmationHint as describeReviewConfirmationHint,
	reviewDescription as describeReviewDescription,
	unsavedChangesHint as describeUnsavedChangesHint
} from "@/components/networkPolicy/policyFlow.js";

const emptyPolicy = () => ({managed: false, groups: []});

// Collapsed preview shows the first 8 lines; the footer names that number so the operator knows
// how much of the ruleset is hidden.
const PREVIEW_LINE_LIMIT = 8;
// Hashes are 64 hex characters; the full value stays in the title, the copy button and the diff
// check, the row only shows enough to compare two of them by eye.
const SHORT_HASH_HEAD = 12;
const SHORT_HASH_TAIL = 8;

export default {
	name: "networkPolicyModal",
	components: {LocaleText},
	props: {
		target: {type: Object, required: true}
	},
	emits: ["close", "changed"],
	data(){
		return {
			store: DashboardConfigurationStore(),
			activeTab: "overview",
			policy: emptyPolicy(),
			tunnelAddress: "",
			capabilities: null,
			revisions: [],
			expandedRevisionId: "",
			previewRuleset: "",
			previewHash: "",
			previewRequired: true,
			hasPersistedPolicy: false,
			persistedPolicy: null,
			persistedSignature: "",
			disableConfirmation: false,
			suppressTunnelAddressWatch: false,
			loading: true,
			applying: false,
			error: "",
			previouslyFocused: null,
			rulesetExpanded: false,
			tabs: [
				{key: "overview", icon: "bi bi-layout-text-sidebar-reverse", label: "Overview"},
				{key: "rules", icon: "bi bi-signpost-split", label: "Access rules"},
				{key: "review", icon: "bi bi-clipboard-check", label: "Review and history"}
			]
		}
	},
	computed: {
		modalTheme(){
			return this.store.Configuration?.Server?.dashboard_theme || "dark";
		},
		tunnelAddresses(){
			const explicitAddresses = Array.isArray(this.target.tunnelAddresses)
				? this.target.tunnelAddresses
				: [];
			const peerAddresses = String(this.target.peer?.allowed_ip || "")
				.split(",")
				.map(value => value.trim())
				.filter(value => /\/(32|128)$/.test(value))
				.map(value => value.replace(/\/(32|128)$/, ""));
			return [...new Set([...explicitAddresses, ...peerAddresses].filter(Boolean))];
		},
		canManage(){
			return this.capabilities?.capabilities?.supported === true && !this.loading && !this.applying
		},
		canReview(){
			// Turning forwarded access control off is a saveable change in its own right: the API
			// accepts managed=false and rejects rules alongside it, so there is nothing left to
			// validate. It still has to be a real change, otherwise a Peer that was never
			// configured gets a pointless deactivate revision. That is exactly the rule the
			// old inline version broke: a Peer being disabled has no rules to validate, so the
			// button stayed dead and the switch looked unsavable.
			return canReviewPolicy(this.policy, this.hasUnappliedChanges);
		},
		allPortsRuleCount(){
			return this.policy.groups.filter((group) => group.protocol !== "icmp" && group.allPorts).length;
		},
		totalRuleCount(){
			return this.policy.groups.reduce((total, group) => total + this.flattenedRuleCount(group), 0);
		},
		primaryActionStep(){
			return primaryAction(this.policy, this.previewRequired)
		},
		primaryActionLabel(){
			// Confirming a removal says "Confirm disable"; labelling it "Apply changes" tells the
			// operator the opposite of what the next click does.
			return this.primaryActionStep.label
		},
		primaryActionIcon(){
			return this.primaryActionStep.icon
		},
		previewStale(){
			return this.previewRequired && Boolean(this.previewRuleset)
		},
		reviewHint(){
			if (this.previewStale) return "The rules have changed since the last review. Save again to regenerate the preview."
			if (this.previewRuleset) return describeReviewConfirmationHint(this.policy)
			return "Save changes to generate the exact nftables rules."
		},
		previewRuleLines(){
			const text = this.previewRuleset || ""
			return text ? text.split("\n") : []
		},
		shownPreviewRuleset(){
			if (this.rulesetExpanded || this.previewRuleLines.length <= PREVIEW_LINE_LIMIT) return this.previewRuleset
			return this.previewRuleLines.slice(0, PREVIEW_LINE_LIMIT).join("\n")
		},
		previewHasMoreLines(){
			return this.previewRuleLines.length > PREVIEW_LINE_LIMIT
		},
		previewLineSummary(){
			const total = this.previewRuleLines.length
			if (this.previewHasMoreLines && !this.rulesetExpanded){
				return this.formatLocale("Total {total} lines, showing the first {shown}", {total, shown: PREVIEW_LINE_LIMIT})
			}
			return this.formatLocale("Total {total} lines", {total})
		},
		rulesetToggleLabel(){
			return this.rulesetExpanded ? this.GetLocale("Collapse") : this.GetLocale("Expand all")
		},
		lastAppliedRevision(){
			return this.revisions.find((revision) => revision.status === "applied") || null
		},
		appliedVersion(){
			const revision = this.lastAppliedRevision
			return revision && revision.version !== null && revision.version !== undefined
				? revision.version
				: null
		},
		previewDiffMatches(){
			const applied = this.lastAppliedRevision
			if (!applied) return false
			// The preview hash covers every active policy on the gateway, while a revision stores
			// this Peer's policy hash alone, so the two only agree while this Peer is the only
			// active one. "No unapplied edits" is the reliable signal: the draft is still the
			// policy that was applied, so the fresh preview matches it.
			if (applied.hash && applied.hash === this.previewHash) return true
			return !this.hasUnappliedChanges
		},
		previewDiffText(){
			if (!this.previewHash) return ""
			const applied = this.lastAppliedRevision
			if (!applied) return this.GetLocale("Difference: no applied version yet")
			if (this.previewDiffMatches){
				return this.formatLocale("Difference: matches applied v{version} (no changes)", {version: applied.version})
			}
			return this.GetLocale("Difference: differs from the applied version (pending confirmation)")
		},
		reviewDescriptionText(){
			// Disabling still generates a real ruleset (flush + chains), so this panel renders for
			// it too - it just must not promise that traffic "will be denied".
			return describeReviewDescription(this.policy)
		},
		previewConfirmHint(){
			return describePreviewConfirmationHint(this.policy)
		},
		unsavedChangesHintText(){
			// Same objection as the review footer: what sits under the badge must describe the click
			// the operator is about to make, and for a switched-off Peer that click removes rules.
			return describeUnsavedChangesHint(this.policy)
		},
		policySignature(){
			return this.projectSignature(this.policy)
		},
		hasUnappliedChanges(){
			return this.policySignature !== this.persistedSignature
		},
		policyFlowState(){
			// One snapshot handed to the three helpers below, so the badge wording, colour and
			// icon can never disagree with each other again.
			return {
				loading: this.loading,
				managed: this.policy.managed,
				previewRequired: this.previewRequired,
				previewRuleset: this.previewRuleset,
				hasUnappliedChanges: this.hasUnappliedChanges,
				hasPersistedPolicy: this.hasPersistedPolicy
			}
		},
		changeState(){
			return describePolicyState(this.policyFlowState)
		},
		changeStateClass(){
			return describePolicyStateClass(this.policyFlowState)
		},
		policyStateIcon(){
			return describePolicyStateIcon(this.policyFlowState)
		},
		policyModeDescription(){
			return this.policy.managed
				? "Only the destinations below are allowed. All other forwarded traffic from this Peer is denied after application."
				: "Forwarding access control is off. This Peer keeps the gateway's existing forwarding behavior."
		},
		headerStatusText(){
			// Status pill wording from the design: an applied policy names its version, a pending
			// edit is a draft, and a fresh preview names the next step. Colour and icon still come
			// from policyFlow so the three can never disagree.
			if (this.changeState === "Applied" && this.appliedVersion !== null){
				return this.formatLocale("Applied · v{version}", {version: this.appliedVersion})
			}
			if (this.changeState === "Preview ready - confirm to apply"
				|| this.changeState === "Preview ready - confirm to disable"){
				return this.GetLocale("Preview ready · awaiting apply")
			}
			if (this.changeState === "Changes not applied"){
				return this.GetLocale("Draft · preview outdated")
			}
			return this.GetLocale(this.changeState)
		},
		stateBarText(){
			if (this.changeState === "Applied" && this.appliedVersion !== null){
				return this.formatLocale("Policy applied · matches nftables rules (v{version})", {version: this.appliedVersion})
			}
			return this.GetLocale(this.changeState)
		},
		rulesSummaryText(){
			const targets = this.policy.groups.length
			const rules = this.policy.groups.reduce((total, group) => total + this.flattenedRuleCount(group), 0)
			return this.formatLocale("{targets} targets · {rules} rules · every configured target allows ICMP probing", {targets, rules})
		},
		effectAllowText(){
			if (!this.policy.groups.length){
				return this.GetLocale("Allow: no destination (all forwarded traffic is denied).")
			}
			const targets = this.policy.groups.map((group) => this.formatLocale("{destination} {protocol} {ports}", {
				destination: group.destination || "-",
				protocol: group.protocol.toUpperCase(),
				ports: this.effectPortText(group)
			}).trim())
			return this.formatLocale("Allow: {targets}; every target also allows ICMP probing.", {
				targets: targets.join(this.GetLocale("Target list separator"))
			})
		},
		effectRejectText(){
			return this.GetLocale("Deny: all other forwarded traffic from this Peer (gateway SSH and WireGuard listeners are unaffected).")
		},
		effectPreviewHint(){
			return this.GetLocale("Preview again after editing; only a preview matching the current draft can be applied.")
		},
		rulesHintText(){
			if (this.hasUnappliedChanges) return this.GetLocale("You have unsaved changes. Preview them before applying.")
			return this.GetLocale("Save changes to generate the exact nftables rules, then apply them after review.")
		}
	},
	watch: {
		policy: {
			deep: true,
			handler(){
				if (!this.loading){
					this.previewRequired = true
					this.disableConfirmation = false
				}
			}
		},
		tunnelAddress(newAddress, oldAddress){
			if (this.suppressTunnelAddressWatch){
				this.suppressTunnelAddressWatch = false
				return
			}
			if (this.loading || newAddress === oldAddress){
				return
			}
			if (this.hasUnappliedChanges
				&& !window.confirm(GetLocale("You have unsaved changes. Switching the tunnel address will discard them. Continue?"))){
				this.suppressTunnelAddressWatch = true
				this.tunnelAddress = oldAddress
				return
			}
			this.previewRequired = true
			this.loadPolicy()
		}
	},
	async mounted(){
		this.previouslyFocused = document.activeElement
		document.addEventListener("keydown", this.onKeydown)
		this.tunnelAddress = this.tunnelAddresses.includes(this.target.tunnelAddress)
			? this.target.tunnelAddress
			: this.tunnelAddresses[0] || "";
		await Promise.all([this.loadCapabilities(), this.loadPolicy()]);
		if (!this.hasPersistedPolicy && this.policy.groups.length === 0){
			this.activeTab = "rules";
		}
		await this.$nextTick()
		this.$refs.dialogEl?.focus?.()
	},
	beforeUnmount(){
		document.removeEventListener("keydown", this.onKeydown)
		if (this.previouslyFocused && typeof this.previouslyFocused.focus === "function"){
			this.previouslyFocused.focus()
		}
	},
	methods: {
		GetLocale,
		formatLocale(key, params = {}){
			// Locale entries keep {name} placeholders so the sentence stays translatable; the
			// caller fills the live values (version, counts, target list) here.
			let text = this.GetLocale(key)
			for (const [name, value] of Object.entries(params)){
				text = text.split(`{${name}}`).join(String(value))
			}
			return text
		},
		shortHash(value){
			const text = String(value || "")
			if (text.length <= SHORT_HASH_HEAD + SHORT_HASH_TAIL + 1) return text
			return `${text.slice(0, SHORT_HASH_HEAD)}…${text.slice(-SHORT_HASH_TAIL)}`
		},
		async copyText(text){
			if (!text) return false
			try {
				await navigator.clipboard.writeText(text)
			}catch (_) {
				const textarea = document.createElement("textarea")
				textarea.value = text
				document.body.appendChild(textarea)
				textarea.select()
				document.execCommand("copy")
				textarea.remove()
			}
			return true
		},
		async copyHash(value){
			if (!value) return
			await this.copyText(value)
			this.store.newMessage("WGDashboard", this.GetLocale("Hash copied"), "success")
		},
		effectPortText(group){
			if (group.protocol === "icmp") return ""
			if (group.allPorts) return this.GetLocale("All ports")
			return (group.ports || [])
				.filter((port) => port.from !== null && port.from !== undefined && port.from !== "")
				.map(portLabel)
				.join(this.GetLocale("Port list separator"))
		},
		onTabKeydown(event, index){
			if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return
			const total = this.tabs.length
			let next = index
			if (event.key === "ArrowLeft") next = (index - 1 + total) % total
			else if (event.key === "ArrowRight") next = (index + 1) % total
			else if (event.key === "Home") next = 0
			else next = total - 1
			event.preventDefault()
			this.activeTab = this.tabs[next].key
			this.$nextTick(() => {
				const buttons = this.$refs.tablist?.querySelectorAll('[role="tab"]')
				if (buttons && buttons[next]) buttons[next].focus()
			})
		},
		onKeydown(event){
			if (event.key === "Escape"){
				event.preventDefault()
				if (this.disableConfirmation){ this.disableConfirmation = false; return }
				this.closeModal()
				return
			}
			if (event.key !== "Tab") return
			const root = this.$refs.dialogEl
			if (!root) return
			const focusable = [...root.querySelectorAll('button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled])')]
				.filter(element => element.offsetParent !== null)
			if (!focusable.length) return
			const first = focusable[0]
			const last = focusable[focusable.length - 1]
			if (event.shiftKey && document.activeElement === first){
				event.preventDefault()
				last.focus()
			}else if (!event.shiftKey && document.activeElement === last){
				event.preventDefault()
				first.focus()
			}
		},
		closeModal(){
			if (this.hasUnappliedChanges && !window.confirm(GetLocale("You have unsaved changes. Close this window and discard them?"))) return
			this.$emit("close")
		},
		async copyRuleset(){
			const text = this.previewRuleset || ""
			if (!text) return
			try {
				await navigator.clipboard.writeText(text)
				this.store.newMessage("WGDashboard", GetLocale("Rules copied"), "success")
			}catch (_) {
				const textarea = document.createElement("textarea")
				textarea.value = text
				document.body.appendChild(textarea)
				textarea.select()
				document.execCommand("copy")
				textarea.remove()
				this.store.newMessage("WGDashboard", GetLocale("Rules copied"), "success")
			}
		},
		canSubmitChange(step){
			// Both tabs drive one primary action, so both ask the same predicate. The gate used to be
			// spelled out inline in the template, which is the shape that hid the "switched forwarded
			// access control off and Save never became clickable" defect: the single condition that
			// decides whether the operator can click at all was the one condition no test could see.
			return canSubmitPolicyChange({
				step,
				canManage: this.canManage,
				canReview: this.canReview,
				previewRuleset: this.previewRuleset,
				hasUnappliedChanges: this.hasUnappliedChanges
			});
		},
		projectSignature(policy){
			return JSON.stringify({
				managed: Boolean(policy.managed),
				groups: (policy.groups || []).map((group) => ({
					destination: group.destination,
					protocol: group.protocol,
					allPorts: Boolean(group.allPorts),
					ports: (group.ports || []).map((port) => ({from: port.from, to: port.to}))
				}))
			})
		},
		basePayload(){
			return {
				configuration_name: this.target.configurationName,
				peer_public_key: this.target.peer.id,
				tunnel_address: this.tunnelAddress,
				managed: this.policy.managed,
				rules: flattenGroups(this.policy.groups)
			}
		},
		async loadCapabilities(){
			await fetchGet("/api/networkPolicy/capabilities", {}, (res) => {
				if (res.status){
					this.capabilities = res.data;
				}else{
					this.error = res.message;
				}
			});
		},
		async loadPolicy(){
			if (!this.tunnelAddress){
				this.error = GetLocale("This Peer needs a single-host Allowed IP before a forwarding policy can be managed.");
				this.loading = false;
				return;
			}
			await fetchPost("/api/networkPolicy/get", this.basePayload(), (res) => {
				if (res.status){
					const stored = res.data.policy;
					this.policy = stored
						? {managed: Boolean(stored.managed), groups: groupRules(stored.rules)}
						: emptyPolicy();
					this.hasPersistedPolicy = Boolean(stored);
					this.persistedPolicy = JSON.parse(JSON.stringify(this.policy));
					this.persistedSignature = this.projectSignature(this.policy);
					this.revisions = res.data.revisions || [];
					this.previewRequired = true;
					this.previewRuleset = "";
				}else{
					this.error = res.message;
				}
				this.loading = false;
			});
		},
		addGroup(){
			if (!this.policy.managed){
				this.policy.managed = true
			}
			this.policy.groups.push(emptyPortGroup())
		},
		onManagedChange(){
			if (!this.policy.managed){
				if (this.policy.groups.length
					&& !window.confirm(GetLocale("Turn off forwarded access control? The destination groups in this window will be cleared."))){
					this.policy.managed = true;
					return;
				}
				this.policy.groups = [];
			}
		},
		removeGroup(index){
			this.policy.groups.splice(index, 1);
		},
		addPort(group, range = false){
			group.ports.push({...emptyPort(), showRange: range});
		},
		removePort(group, index){
			group.ports.splice(index, 1);
		},
		onAllPortsChange(group){
			group.touched = true;
			if (group.allPorts){
				group.ports = [];
			}else if (!group.ports.length){
				group.ports = [emptyPort()];
			}
		},
		setProtocol(group, protocol){
			if (group.protocol === protocol) return;
			group.protocol = protocol;
			this.onProtocolChange(group);
		},
		onProtocolChange(group){
			group.touched = true;
			if (group.protocol === "icmp"){
				group.allPorts = false;
				group.ports = [];
			}else if (!group.ports.length){
				group.allPorts = false;
				group.ports = [emptyPort()];
			}
		},
		groupValidation(groupIndex){
			return validatePolicyGroups(this.policy.groups)[groupIndex] || {groupError: "", portErrors: []};
		},
		groupError(groupIndex){
			const group = this.policy.groups[groupIndex];
			if (!group || !group.touched) return "";
			return this.groupValidation(groupIndex).groupError;
		},
		portError(groupIndex, portIndex){
			const group = this.policy.groups[groupIndex];
			if (!group || !group.touched) return "";
			return this.groupValidation(groupIndex).portErrors[portIndex] || "";
		},
		markTouched(group){
			group.touched = true;
		},
		portGroupSummary(group){
			if (group.protocol === "icmp") return GetLocale("No ports for ICMP");
			if (group.allPorts) return GetLocale("All ports");
			return group.ports.map(portLabel).join(", ");
		},
		overviewDestination(group){
			return String(group.destination || "-").replace(/\/(32|128)$/, "");
		},
		overviewPortSummary(group){
			if (group.allPorts) return GetLocale("All ports (compact)");
			return group.ports.map(portLabel).join(",");
		},
		overviewRuleText(group){
			if (group.protocol === "icmp") return "ICMP";
			return `${group.protocol.toUpperCase()} ${this.overviewPortSummary(group)}`;
		},
		flattenedRuleCount(group){
			return flattenGroups([group]).length;
		},
		async copyPeerKey(){
			const peerKey = this.target.peer?.id || "";
			if (!peerKey) return;
			try {
				await navigator.clipboard.writeText(peerKey);
				this.store.newMessage("WGDashboard", GetLocale("Peer public key copied"), "success");
			} catch (_) {
				const input = document.createElement("textarea");
				input.value = peerKey;
				document.body.appendChild(input);
				input.select();
				document.execCommand("copy");
				input.remove();
				this.store.newMessage("WGDashboard", GetLocale("Peer public key copied"), "success");
			}
		},
		async preview(){
			this.error = "";
			if (!this.tunnelAddress){
				this.error = GetLocale("Select a single-host tunnel address first.");
				return;
			}
			for (const group of this.policy.groups){
				group.touched = true;
			}
			await fetchPost("/api/networkPolicy/dryRun", this.basePayload(), (res) => {
				if (res.status){
					this.previewRuleset = res.data.ruleset;
					this.previewHash = res.data.hash;
					this.previewRequired = false;
					this.activeTab = "review";
				}else{
					this.error = res.message;
				}
			});
		},
		async runPrimaryAction(){
			if (!this.canReview){
				this.error = GetLocale("Review the rules, then confirm before applying them to the gateway.")
				return
			}
			if (this.previewRequired){
				await this.preview()
			}else{
				await this.apply()
			}
		},
		async apply(){
			if (this.previewRequired){
				this.error = GetLocale("Preview the generated rules before applying this policy.");
				return;
			}
			this.applying = true;
			this.error = "";
			await fetchPost("/api/networkPolicy/apply", this.basePayload(), (res) => {
				if (res.status){
					// managed=false goes through this same endpoint, so the toast has to
					// say "disabled" or it contradicts the revision history it just wrote.
					this.store.newMessage("WGDashboard", GetLocale(this.policy.managed ? "Network policy applied" : "Network policy disabled"), "success");
					this.previewRequired = true;
					this.previewRuleset = "";
					this.disableConfirmation = false;
					this.loadPolicy();
					this.$emit("changed");
				}else{
					this.error = res.message;
				}
				this.applying = false;
			});
		},
		resetChanges(){
			this.policy = this.persistedPolicy ? JSON.parse(JSON.stringify(this.persistedPolicy)) : emptyPolicy();
			this.previewRequired = true;
			this.previewRuleset = "";
			this.previewHash = "";
			this.disableConfirmation = false;
		},
		requestDeactivate(){
			this.disableConfirmation = !this.disableConfirmation;
		},
		async deactivate(){
			this.applying = true;
			await fetchPost("/api/networkPolicy/deactivate", this.basePayload(), (res) => {
				if (res.status){
					this.store.newMessage("WGDashboard", GetLocale("Network policy disabled"), "success");
					this.policy = emptyPolicy();
					this.previewRuleset = "";
					this.disableConfirmation = false;
					this.loadPolicy();
					this.$emit("changed");
				}else{
					this.error = res.message;
				}
				this.applying = false;
			});
		},
		async rollback(revisionId){
			if (!window.confirm(GetLocale("Roll back to this revision? The current policy will be replaced."))) return;
			this.applying = true;
			await fetchPost("/api/networkPolicy/rollback", {revision_id: revisionId}, (res) => {
				if (res.status){
					this.store.newMessage("WGDashboard", GetLocale("Network policy rolled back"), "success");
					this.loadPolicy();
					this.$emit("changed");
				}else{
					this.error = res.message;
				}
				this.applying = false;
			});
		},
		toggleRevision(revisionId){
			this.expandedRevisionId = this.expandedRevisionId === revisionId ? "" : revisionId;
		},
		revisionPortLabel(rule){
			if (rule.protocol === "icmp") return GetLocale("No ports for ICMP");
			if (rule.ports === null) return GetLocale("All ports");
			return rule.ports.from === rule.ports.to
				? String(rule.ports.from)
				: `${rule.ports.from}-${rule.ports.to}`;
		},
		formatHistoryTime(value){
			if (!value) return "";
			const date = new Date(String(value).replace(" ", "T") + "Z");
			if (Number.isNaN(date.getTime())) return String(value);
			const pad2 = (part) => String(part).padStart(2, "0");
			const dayStart = (candidate) => new Date(candidate.getFullYear(), candidate.getMonth(), candidate.getDate()).getTime();
			const days = Math.round((dayStart(new Date()) - dayStart(date)) / 86400000);
			const hhmm = `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
			if (days === 0) return `${GetLocale("Today")} ${hhmm}`;
			if (days === 1) return `${GetLocale("Yesterday")} ${hhmm}`;
			return `${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${hhmm}`;
		}
	}
}
</script>

<template>
	<Teleport to="body">
		<div class="network-policy-overlay" :data-bs-theme="modalTheme">
			<div ref="dialogEl" class="dashboardModal network-policy-workbench bg-body shadow p-4 p-md-4" role="dialog" aria-modal="true" aria-labelledby="network-policy-dialog-title" tabindex="-1">
				<header class="policy-header">
					<div class="policy-heading">
						<div class="policy-heading-icon"><i class="bi bi-shield-lock"></i></div>
						<div class="policy-heading-copy">
							<h5 id="network-policy-dialog-title"><LocaleText t="Network Policy" /></h5>
							<p><LocaleText t="Control this Peer's forwarded access without changing gateway services." /></p>
						</div>
					</div>
					<div class="policy-header-status ms-auto" :class="changeStateClass" role="status">
						<i :class="policyStateIcon"></i><span>{{ headerStatusText }}</span>
					</div>
					<button type="button" class="btn-close" :title="GetLocale('Close')" @click="closeModal"></button>
				</header>

			<div v-if="error" class="policy-notice policy-notice-danger"><i class="bi bi-exclamation-octagon"></i>{{ error }}</div>
			<div v-if="capabilities && !capabilities.capabilities?.supported" class="policy-notice policy-notice-warning">
				<i class="bi bi-exclamation-triangle"></i>
				{{ capabilities.capabilities?.message }}
			</div>
			<div v-if="target.restricted" class="policy-notice policy-notice-warning">
				<i class="bi bi-slash-circle"></i>
				<LocaleText t="Peer access is restricted; its policy is kept and applies again after access is restored" />
			</div>

			<nav ref="tablist" class="policy-tabs mb-3" role="tablist" :aria-label="GetLocale('Network policy sections')">
				<button v-for="(tab, tabIndex) in tabs" :key="tab.key" type="button" class="policy-tab" :class="{active: activeTab === tab.key}" role="tab" :id="`policy-tab-${tab.key}`" :aria-controls="`policy-panel-${tab.key}`" :aria-selected="activeTab === tab.key" :tabindex="activeTab === tab.key ? 0 : -1" @click="activeTab = tab.key" @keydown="onTabKeydown($event, tabIndex)"><i :class="tab.icon"></i><span><LocaleText :t="tab.label" /></span></button>
			</nav>

			<div v-if="activeTab === 'overview'" id="policy-panel-overview" class="policy-tab-panel" role="tabpanel" aria-labelledby="policy-tab-overview">
			<section class="policy-target mb-3">
				<div class="policy-target-identity">
					<span class="policy-field-label"><LocaleText t="Peer" /></span>
					<strong>{{ target.peer.name || target.peer.id }}</strong>
					<div class="policy-target-meta"><LocaleText t="Configuration" /> <code>{{ target.configurationName || "-" }}</code></div>
				</div>
				<label class="policy-address-control">
					<span class="policy-field-label"><LocaleText t="Peer tunnel address" /></span>
					<select class="form-select" v-model="tunnelAddress" :disabled="loading || tunnelAddresses.length === 0">
						<option v-for="address in tunnelAddresses" :key="address" :value="address">{{ address }}</option>
					</select>
				</label>
				<div class="policy-key-row">
					<div class="min-w-0">
						<span class="policy-field-label"><LocaleText t="Peer public key" /></span>
						<code class="policy-key" :title="target.peer.id">{{ target.peer.id }}</code>
					</div>
					<button type="button" class="btn btn-sm btn-outline-secondary policy-copy-button" :title="GetLocale('Copy peer public key')" @click="copyPeerKey"><i class="bi bi-copy"></i><span class="ms-1"><LocaleText t="Copy" /></span></button>
				</div>
			</section>

			<div class="policy-state mb-3" :class="changeStateClass">
				<i :class="policyStateIcon"></i>
				<div class="policy-state-copy">
					<strong>{{ stateBarText }}</strong>
					<span v-if="hasUnappliedChanges" class="ms-1"><LocaleText :t="unsavedChangesHintText" /></span>
					<span v-else-if="!previewRequired && previewRuleset" class="ms-1"><LocaleText :t="previewConfirmHint" /></span>
				</div>
				<button v-if="hasPersistedPolicy" type="button" class="btn btn-link btn-sm p-0 policy-state-link" @click="activeTab = 'review'"><LocaleText t="View policy history" /> →</button>
			</div>

			<section v-if="policy.groups.length" class="policy-section mb-3">
				<div class="d-flex flex-wrap align-items-center gap-2 mb-2">
					<h6 class="mb-0"><LocaleText t="Allowed destinations" /></h6>
					<span class="small text-muted">{{ policy.groups.length }} <LocaleText t="targets" /> · {{ totalRuleCount }} <LocaleText t="rules" /></span>
					<button type="button" class="btn btn-link btn-sm p-0 ms-auto" @click="activeTab = 'rules'"><LocaleText t="Edit access rules" /> →</button>
				</div>
				<div class="policy-target-summary-grid">
					<div v-for="group in policy.groups" :key="group.uid" class="policy-target-summary-row">
						<code>{{ overviewDestination(group) }}</code>
						<span>{{ overviewRuleText(group) }}</span>
					</div>
				</div>
				<p class="small text-muted mt-2 mb-0"><LocaleText t="Each configured destination also permits ICMP diagnostics for that destination." /></p>
			</section>

			<section v-if="hasPersistedPolicy && policy.managed" class="policy-danger-zone mb-3">
				<div class="policy-danger-copy">
					<div class="policy-danger-title"><i class="bi bi-shield-x me-1"></i><LocaleText t="Disable forwarding access control" /></div>
					<div class="small text-muted"><LocaleText t="After disabling, this Peer is no longer restricted by this policy and returns to the gateway's existing forwarding behavior." /></div>
				</div>
				<div class="d-flex flex-wrap justify-content-end gap-2">
					<button v-if="!disableConfirmation" type="button" class="btn btn-outline-danger" :disabled="!canManage" @click="requestDeactivate"><i class="bi bi-shield-x me-1"></i><LocaleText t="Disable policy"></LocaleText></button>
					<button v-else type="button" class="btn btn-danger" :disabled="!canManage" @click="deactivate"><i class="bi bi-exclamation-octagon me-1"></i><LocaleText t="Confirm disable"></LocaleText></button>
					<button v-if="disableConfirmation" type="button" class="btn btn-outline-secondary" :disabled="applying" @click="requestDeactivate"><LocaleText t="Cancel"></LocaleText></button>
				</div>
			</section>
			</div>

			<div v-if="activeTab === 'rules'" id="policy-panel-rules" class="policy-tab-panel" role="tabpanel" aria-labelledby="policy-tab-rules">
			<section class="policy-section policy-switch-section mb-3">
				<div class="d-flex align-items-start gap-3">
					<div class="form-check form-switch m-0 pt-1">
						<input class="form-check-input" id="network-policy-managed" type="checkbox" v-model="policy.managed" :disabled="!canManage" @change="onManagedChange">
					</div>
					<div>
						<label class="form-check-label fw-semibold" for="network-policy-managed"><LocaleText t="Enable forwarded access control" /></label>
						<div class="small text-muted"><LocaleText :t="policyModeDescription" /></div>
					</div>
				</div>
			</section>
			<section class="policy-section policy-rules-section mb-3" :class="{'policy-section-disabled': !policy.managed}">
				<div class="d-flex align-items-center gap-2 mb-1">
					<div>
						<h6 class="mb-0"><LocaleText t="Allowed destinations" /></h6>
						<div class="small text-muted"><LocaleText t="Add each network service this Peer may reach." /></div>
					</div>
					<button type="button" class="btn btn-sm btn-outline-primary ms-auto" :disabled="!canManage" :title="GetLocale('Add destination group')" @click="addGroup"><i class="bi bi-plus-lg"></i><span class="ms-1"><LocaleText t="Add destination group" /></span></button>
				</div>
				<fieldset :disabled="!policy.managed || !canManage" class="policy-rules-fieldset">
				<div v-for="(group, groupIndex) in policy.groups" :key="group.uid" class="policy-target-group">
					<div class="policy-target-group-head">
						<input class="form-control policy-dest-input" :class="{'is-invalid': groupError(groupIndex)}" :aria-invalid="Boolean(groupError(groupIndex))" :aria-describedby="groupError(groupIndex) ? `policy-group-error-${group.uid}` : null" v-model.trim="group.destination" placeholder="192.0.2.53/32" :aria-label="GetLocale('Destination IP or CIDR')" @blur="markTouched(group)">
						<div class="policy-proto-group" role="group" :aria-label="GetLocale('Protocol')">
							<button v-for="protocol in ['tcp', 'udp', 'icmp']" :key="protocol" type="button" class="policy-proto-btn" :class="{active: group.protocol === protocol}" :aria-pressed="group.protocol === protocol" @click="setProtocol(group, protocol)">{{ protocol.toUpperCase() }}</button>
						</div>
						<label v-if="group.protocol !== 'icmp'" class="form-check m-0 policy-allports-check" :title="GetLocale('Allow every port on this destination')">
							<input class="form-check-input" type="checkbox" v-model="group.allPorts" @change="onAllPortsChange(group)">
							<span class="form-check-label"><LocaleText t="All ports" /></span>
						</label>
						<button type="button" class="btn btn-outline-danger policy-group-remove" :title="GetLocale('Remove destination group')" @click="removeGroup(groupIndex)"><i class="bi bi-trash"></i></button>
					</div>
					<div v-if="groupError(groupIndex)" :id="`policy-group-error-${group.uid}`" class="invalid-feedback d-block policy-group-error">{{ GetLocale(groupError(groupIndex)) }}</div>
					<div v-if="group.protocol === 'icmp'" class="policy-target-group-body policy-target-group-body-muted"><i class="bi bi-activity me-1"></i><LocaleText t="No ports for ICMP" /></div>
					<div v-else-if="group.allPorts" class="policy-target-group-body policy-target-group-body-muted"><i class="bi bi-infinity me-1"></i><LocaleText t="All ports are allowed for this destination." /></div>
					<div v-else class="policy-target-group-body">
						<div class="policy-target-ports-label"><LocaleText t="Ports" /></div>
						<div class="policy-port-grid">
							<div v-for="(port, portIndex) in group.ports" :key="port.uid" class="policy-port-cell">
								<div class="policy-port-chip" :class="{'is-invalid': portError(groupIndex, portIndex)}">
									<input class="policy-port-from" type="number" min="1" max="65535" v-model.number="port.from" :placeholder="GetLocale('From')" :aria-label="GetLocale('From')" :aria-invalid="Boolean(portError(groupIndex, portIndex))" :aria-describedby="portError(groupIndex, portIndex) ? `policy-port-error-${group.uid}-${port.uid}` : null" @blur="markTouched(group)">
									<template v-if="port.showRange">
										<span class="policy-port-dash">–</span>
										<input class="policy-port-to" type="number" min="1" max="65535" v-model.number="port.to" :placeholder="GetLocale('To')" :aria-label="GetLocale('To')" :aria-invalid="Boolean(portError(groupIndex, portIndex))" :aria-describedby="portError(groupIndex, portIndex) ? `policy-port-error-${group.uid}-${port.uid}` : null" @blur="markTouched(group)">
									</template>
									<button type="button" class="policy-port-remove" :title="GetLocale('Remove port')" :aria-label="GetLocale('Remove port')" @click="removePort(group, portIndex)">×</button>
								</div>
								<div v-if="portError(groupIndex, portIndex)" :id="`policy-port-error-${group.uid}-${port.uid}`" class="invalid-feedback d-block policy-port-error">{{ GetLocale(portError(groupIndex, portIndex)) }}</div>
							</div>
							<button type="button" class="btn btn-sm btn-outline-primary policy-port-add" :title="GetLocale('Add port')" @click="addPort(group)"><i class="bi bi-plus-lg"></i><span class="ms-1"><LocaleText t="Add port" /></span></button>
							<button type="button" class="btn btn-sm btn-outline-secondary policy-port-add-range" :title="GetLocale('Add port range')" @click="addPort(group, true)"><i class="bi bi-arrows-expand"></i><span class="ms-1"><LocaleText t="Add port range" /></span></button>
						</div>
						<div class="form-text mt-2 mb-0"><LocaleText t="Leave the end port empty to allow one port." /></div>
					</div>
					<div v-if="group.protocol !== 'icmp' && !group.allPorts" class="policy-group-icmp"><i class="bi bi-activity"></i><span><LocaleText t="Also allows ICMP probing" /></span></div>
				</div>
				</fieldset>
				<div v-if="!policy.managed" class="empty-rules empty-rules-muted"><i class="bi bi-slash-circle me-2"></i><LocaleText t="Enable forwarded access control to configure allowed destinations." /></div>
				<div v-else-if="policy.groups.length === 0" class="empty-rules"><i class="bi bi-exclamation-triangle me-2"></i><LocaleText t="No destination is allowed. Applying this policy denies all forwarded traffic for this Peer." /></div>
				<div v-else class="small text-muted mt-2"><i class="bi bi-activity me-1"></i><span>{{ rulesSummaryText }}</span></div>
			</section>
			<section class="policy-section policy-effect mb-3">
				<h6 class="mb-2"><i class="bi bi-shield-check me-1"></i><LocaleText t="After application (preview)" /></h6>
				<template v-if="policy.managed">
					<p class="policy-effect-line mb-1">{{ effectAllowText }}</p>
					<p class="policy-effect-line mb-1">{{ effectRejectText }}</p>
					<p class="policy-effect-hint mb-0">{{ effectPreviewHint }}</p>
				</template>
				<p v-else class="small text-muted mb-0"><LocaleText t="Forwarding access control is off. This Peer keeps the gateway's existing forwarding behavior." /></p>
			</section>
			<section class="policy-tab-actions policy-rules-actions">
				<div class="small text-muted"><i :class="[hasUnappliedChanges ? 'bi bi-exclamation-triangle text-warning' : 'bi bi-save text-primary', 'me-1']"></i><span>{{ rulesHintText }}</span></div>
				<div class="d-flex flex-wrap gap-2 ms-auto">
					<button v-if="hasUnappliedChanges || previewRuleset" type="button" class="btn btn-outline-secondary" :disabled="applying" @click="resetChanges"><i class="bi bi-arrow-counterclockwise me-1"></i><LocaleText t="Discard changes"></LocaleText></button>
					<button type="button" class="btn btn-primary" :disabled="!canSubmitChange('rules')" @click="runPrimaryAction"><span v-if="applying" class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span><i v-else :class="[primaryActionIcon, 'me-1']"></i><LocaleText :t="primaryActionLabel"></LocaleText></button>
				</div>
			</section>
			</div>

			<div v-if="activeTab === 'review'" id="policy-panel-review" class="policy-tab-panel" role="tabpanel" aria-labelledby="policy-tab-review">
			<div v-if="previewStale" class="policy-notice policy-notice-warning mb-3"><i class="bi bi-exclamation-triangle"></i><LocaleText t="The rules have changed since the last review. Save again to regenerate the preview." /></div>
			<div v-if="previewRuleset" class="preview-panel mb-3" :class="{'preview-stale': previewStale}">
				<div class="preview-heading">
					<div><i :class="policy.managed ? 'bi bi-eye' : 'bi bi-shield-x'"></i><strong><LocaleText t="Generated nftables rules" /></strong></div>
					<span class="preview-hash">
						<code :title="previewHash">{{ shortHash(previewHash) }}</code>
						<button type="button" class="btn btn-link btn-sm p-0" :disabled="!previewHash" @click="copyHash(previewHash)"><LocaleText t="Copy" /></button>
					</span>
				</div>
				<div class="preview-description"><LocaleText :t="reviewDescriptionText" /></div>
				<div class="policy-checks small mb-2">
					<div><i class="bi bi-check-circle-fill text-success me-2"></i><LocaleText t="nftables syntax check passed in an isolated temporary table. No live forwarding rule was changed." /></div>
					<div><i class="bi bi-shield-check text-primary me-2"></i><LocaleText t="Scope is limited to forwarded traffic from this Peer. Gateway SSH and WireGuard listener traffic are not changed." /></div>
					<div v-if="allPortsRuleCount" class="text-warning-emphasis"><i class="bi bi-exclamation-triangle-fill me-2"></i><LocaleText t="One or more rules allow all ports. Confirm that this broad access is intended." /></div>
					<div v-if="policy.managed"><i class="bi bi-shield-x text-warning-emphasis me-2"></i><LocaleText t="All other forwarded traffic from this Peer will be denied after application." /></div>
					<div v-if="policy.managed"><i class="bi bi-activity text-success me-2"></i><LocaleText t="ICMP diagnostics are allowed for every configured destination." /></div>
				</div>
				<div v-if="policy.groups.length" class="policy-group-summary mb-2">
					<strong><LocaleText t="Port group summary" /></strong>
					<div v-for="(group, groupIndex) in policy.groups" :key="group.uid" class="policy-group-summary-row">
						<code>{{ group.destination }}</code><span class="badge text-bg-secondary">{{ group.protocol.toUpperCase() }}</span><span>{{ portGroupSummary(group) }}</span><span class="text-muted">{{ flattenedRuleCount(group) }} <LocaleText t="flattened rules" /></span>
					</div>
				</div>
				<pre class="ruleset-preview mb-0">{{ shownPreviewRuleset }}</pre>
				<div class="ruleset-controls d-flex align-items-center justify-content-between gap-2 mt-2 small text-muted">
					<span>{{ previewLineSummary }}</span>
					<span class="d-flex gap-3">
						<button v-if="previewHasMoreLines" type="button" class="btn btn-link btn-sm p-0" @click="rulesetExpanded = !rulesetExpanded">{{ rulesetToggleLabel }}</button>
						<button type="button" class="btn btn-link btn-sm p-0" @click="copyRuleset"><LocaleText t="Copy" /></button>
					</span>
				</div>
				<div v-if="previewDiffText" class="policy-diff small mt-2">{{ previewDiffText }}</div>
			</div>

			<div v-else class="empty-rules empty-rules-muted"><i class="bi bi-clipboard2 me-2"></i><LocaleText t="Save changes to generate the exact nftables rules." /></div>

			<section class="policy-tab-actions policy-review-actions">
				<div class="small text-muted"><i :class="[previewStale ? 'bi bi-exclamation-triangle' : (previewRuleset ? 'bi bi-shield-check' : 'bi bi-clipboard-check'), 'text-primary me-1']"></i><LocaleText :t="reviewHint" /></div>
				<div class="d-flex flex-wrap gap-2 ms-auto">
					<button v-if="hasUnappliedChanges || previewRuleset" type="button" class="btn btn-outline-secondary" :disabled="applying" @click="resetChanges"><i class="bi bi-arrow-counterclockwise me-1"></i><LocaleText t="Discard changes" /></button>
					<button type="button" class="btn btn-primary" :disabled="!canSubmitChange('review')" @click="runPrimaryAction"><span v-if="applying" class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span><i v-else :class="[primaryActionIcon, 'me-1']"></i><LocaleText :t="primaryActionLabel"></LocaleText></button>
				</div>
			</section>

			<div v-if="revisions.length" class="policy-history" :class="{'mt-4': previewRuleset}">
				<h6><LocaleText t="Policy history"></LocaleText></h6>
				<p class="small text-muted mb-2"><LocaleText t="Restoring a revision replaces the current policy and asks for confirmation again." /></p>
				<div v-for="revision in revisions" :key="revision.revision_id" class="policy-history-entry">
					<div class="policy-history-row">
						<span class="policy-history-status" :class="revision.status === 'applied' ? 'policy-history-status-success' : revision.status === 'failed' ? 'policy-history-status-danger' : 'policy-history-status-warning'">{{ GetLocale(revision.status) }}</span>
						<span>v{{ revision.version }} · {{ GetLocale(revision.action) }}</span>
						<span class="text-muted text-nowrap">{{ formatHistoryTime(revision.created_at) }}</span>
						<span v-if="revision.actor" class="text-muted text-nowrap policy-history-actor" :title="`${GetLocale('Operator')}: ${revision.actor}`"><i class="bi bi-person me-1"></i>{{ revision.actor }}</span>
						<code :title="revision.hash">{{ shortHash(revision.hash) }}</code>
						<button type="button" class="btn btn-sm btn-outline-secondary" :title="GetLocale(expandedRevisionId === revision.revision_id ? 'Hide rule snapshot' : 'Show rule snapshot')" @click="toggleRevision(revision.revision_id)"><i :class="expandedRevisionId === revision.revision_id ? 'bi bi-chevron-up' : 'bi bi-chevron-down'"></i><span class="ms-1 d-none d-xl-inline"><LocaleText :t="expandedRevisionId === revision.revision_id ? 'Hide rule snapshot' : 'Show rule snapshot'" /></span></button>
						<button type="button" class="btn btn-sm btn-outline-secondary" :title="GetLocale('Restore this revision')" :disabled="applying" @click="rollback(revision.revision_id)"><i class="bi bi-arrow-counterclockwise"></i><span class="ms-1 d-none d-xl-inline"><LocaleText t="Restore this revision" /></span></button>
					</div>
					<div v-if="expandedRevisionId === revision.revision_id" class="policy-history-snapshot">
						<div class="policy-history-mode"><i :class="revision.policy.managed ? 'bi bi-shield-check' : 'bi bi-shield-x'"></i><span><LocaleText :t="revision.policy.managed ? 'Forwarded access control enabled' : 'Forwarded access control disabled'" /></span><span class="ms-auto"><LocaleText t="ICMP follows configured destinations" /></span></div>
						<div v-if="revision.policy.rules.length" class="policy-history-rules">
							<div v-for="(rule, index) in revision.policy.rules" :key="`${revision.revision_id}-${index}`" class="policy-history-rule">
								<code>{{ rule.destination }}</code><span class="badge text-bg-secondary">{{ rule.protocol.toUpperCase() }}</span><span class="text-muted">{{ revisionPortLabel(rule) }}</span>
							</div>
						</div>
						<div v-else class="small text-muted"><LocaleText t="No explicit destination rules" /></div>
					</div>
					</div>
				</div>
				</div>
				<footer v-if="lastAppliedRevision" class="policy-footer d-flex flex-wrap align-items-center gap-2 mt-4 pt-3">
					<span class="small text-muted">
						<LocaleText t="Last applied" />: {{ formatHistoryTime(lastAppliedRevision.created_at) }}
						<template v-if="lastAppliedRevision.actor"> · {{ GetLocale('Operator') }} {{ lastAppliedRevision.actor }}</template>
					</span>
					<div class="d-flex flex-wrap gap-2 ms-auto">
						<button type="button" class="btn btn-sm btn-outline-secondary" :disabled="applying" @click="closeModal"><LocaleText t="Cancel" /></button>
						<button type="button" class="btn btn-sm btn-outline-primary" :disabled="!canManage" @click="activeTab = 'rules'"><LocaleText t="Edit access rules" /></button>
					</div>
				</footer>
			</div>
		</div>
	</Teleport>
</template>

<style scoped>
.network-policy-overlay { position: fixed !important; inset: 0; z-index: 9999; overflow-y: auto; padding: 1.5rem; background-color: rgb(0 0 0 / 45%); backdrop-filter: blur(2px); -webkit-backdrop-filter: blur(2px); }
.network-policy-workbench { width: min(1170px, 100%); min-height: 0; margin: 0 auto; color: var(--bs-body-color); border: 1px solid var(--bs-border-color); border-radius: 8px; }
.policy-header { display: flex; align-items: center; gap: 0.85rem; margin-bottom: 1.4rem; padding-bottom: 1rem; border-bottom: 1px solid var(--bs-border-color); }
.policy-heading { display: flex; min-width: 0; align-items: center; gap: 0.75rem; }
.policy-heading-copy { min-width: 0; }
.policy-heading-copy h5 { margin: 0; color: var(--bs-emphasis-color); font-size: 1rem; font-weight: 650; }
.policy-heading-copy p { margin: 0.2rem 0 0; color: var(--bs-secondary-color); font-size: 0.8rem; line-height: 1.35; }
.policy-heading-icon { display: grid; flex: 0 0 auto; place-items: center; width: 2.35rem; height: 2.35rem; border: 1px solid var(--bs-primary-border-subtle); border-radius: 6px; color: var(--bs-primary); background: var(--bs-primary-bg-subtle); }
.policy-target { display: grid; grid-template-columns: minmax(0, 1fr) minmax(190px, 0.8fr); gap: 1rem; align-items: end; padding: 1rem; color: var(--bs-body-color); border: 1px solid var(--bs-border-color); border-radius: 7px; background: var(--bs-tertiary-bg); }
.policy-target-identity { min-width: 0; }
.policy-field-label { display: block; margin-bottom: 0.3rem; color: var(--bs-secondary-color); font-size: 0.72rem; font-weight: 600; }
.policy-target-identity strong { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.policy-target-meta { margin-top: 0.35rem; color: var(--bs-secondary-color); font-size: 0.8rem; }
.policy-target-meta code { margin-left: 0.3rem; color: var(--bs-emphasis-color); }
.policy-address-control { min-width: 0; }
.policy-address-control select { min-height: 2.25rem; font-family: var(--bs-font-monospace); }
.policy-key-row { grid-column: 1 / -1; display: flex; align-items: end; gap: 0.75rem; padding-top: 0.75rem; border-top: 1px solid var(--bs-border-color); }
.policy-key-row > div { min-width: 0; flex: 1; }
.policy-key { display: block; overflow-wrap: anywhere; color: var(--bs-secondary-color); font-size: 0.72rem; line-height: 1.45; }
.policy-copy-button { flex: 0 0 auto; }
.policy-state { display: flex; align-items: flex-start; gap: 0.65rem; padding: 0.75rem 0.9rem; color: var(--bs-body-color); border: 1px solid var(--bs-border-color); border-radius: 7px; background: var(--bs-tertiary-bg); font-size: 0.86rem; }
.policy-state > i { margin-top: 0.1rem; }
.policy-state-copy { flex: 1 1 auto; min-width: 0; }
.policy-state-link { flex: 0 0 auto; font-size: 0.78rem; text-decoration: none; white-space: nowrap; }
.policy-header-status { display: inline-flex; flex: 0 0 auto; align-items: center; gap: 0.35rem; padding: 0.3rem 0.65rem; border: 1px solid var(--bs-border-color); border-radius: 999px; background: var(--bs-body-bg); font-size: 0.76rem; white-space: nowrap; }
.policy-state-neutral { color: var(--bs-secondary-color); }
.policy-state-info { color: var(--bs-info-text-emphasis); border-color: var(--bs-info-border-subtle); background: var(--bs-info-bg-subtle); }
.policy-state-warning { color: var(--bs-warning-text-emphasis); border-color: var(--bs-warning-border-subtle); background: var(--bs-warning-bg-subtle); }
.policy-state-success { color: var(--bs-success-text-emphasis); border-color: var(--bs-success-border-subtle); background: var(--bs-success-bg-subtle); }
.policy-tabs { display: flex; gap: 0.35rem; padding: 0.35rem; overflow-x: auto; border: 1px solid var(--bs-border-color); border-radius: 7px; background: var(--bs-tertiary-bg); }
.policy-tab { display: inline-flex; flex: 1 0 max-content; align-items: center; justify-content: center; gap: 0.45rem; min-height: 2.4rem; padding: 0.45rem 0.8rem; color: var(--bs-secondary-color); border: 1px solid transparent; border-radius: 5px; background: transparent; font-size: 0.84rem; font-weight: 600; }
.policy-tab:hover { color: var(--bs-emphasis-color); background: var(--bs-secondary-bg); }
.policy-tab.active { color: var(--bs-primary); border-color: var(--bs-primary-border-subtle); background: var(--bs-body-bg); box-shadow: 0 1px 2px rgb(0 0 0 / 8%); }
.policy-tab:focus-visible { outline: 2px solid var(--bs-primary); outline-offset: 1px; }
.policy-tab-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 0.75rem; margin-top: 1rem; }
.policy-overview-actions { justify-content: flex-end; }
.policy-rules-actions, .policy-review-actions { padding-top: 1rem; border-top: 1px solid var(--bs-border-color); }
.policy-notice { display: flex; align-items: flex-start; gap: 0.55rem; margin-bottom: 1rem; padding: 0.7rem 0.85rem; border: 1px solid; border-radius: 7px; font-size: 0.85rem; }
.policy-notice > i { margin-top: 0.1rem; }
.policy-notice-danger { color: var(--bs-danger-text-emphasis); border-color: var(--bs-danger-border-subtle); background: var(--bs-danger-bg-subtle); }
.policy-notice-warning { color: var(--bs-warning-text-emphasis); border-color: var(--bs-warning-border-subtle); background: var(--bs-warning-bg-subtle); }
.policy-section { padding: 1rem; border: 1px solid var(--bs-border-color); border-radius: 7px; background: var(--bs-tertiary-bg); }
.policy-switch-section { background: var(--bs-body-bg); }
.policy-rules-section { padding-bottom: 0.4rem; }
.policy-rules-fieldset { min-width: 0; margin: 0; padding: 0; border: 0; }
.policy-section-disabled { opacity: 0.64; background: var(--bs-secondary-bg); }
.policy-target-group { padding: 0.6rem 0.7rem; margin-bottom: 0.6rem; border: 1px solid var(--bs-border-color); border-radius: 7px; background: var(--bs-secondary-bg); }
.policy-target-group-head { display: flex; flex-wrap: wrap; gap: 0.45rem; align-items: center; }
.policy-target-group-head .form-control, .policy-target-group-head .form-select { min-height: 2.375rem; }
.policy-dest-input { flex: 1 1 180px; max-width: 360px; min-width: 0; }
.policy-proto-select { width: 5.5rem; }
.policy-proto-group { display: inline-flex; gap: 0.25rem; padding: 0.2rem; border: 1px solid var(--bs-border-color); border-radius: 6px; background: var(--bs-body-bg); }
.policy-proto-btn { min-width: 3.1rem; padding: 0.25rem 0.5rem; border: 1px solid transparent; border-radius: 4px; background: transparent; color: var(--bs-secondary-color); font-size: 0.78rem; font-weight: 600; }
.policy-proto-btn:hover { color: var(--bs-emphasis-color); background: var(--bs-secondary-bg); }
.policy-proto-btn.active { color: var(--bs-primary); border-color: var(--bs-primary-border-subtle); background: var(--bs-primary-bg-subtle); }
.policy-proto-btn:focus-visible { outline: 2px solid var(--bs-primary); outline-offset: 1px; }
.policy-allports-check { white-space: nowrap; }
.policy-allports-check .form-check-label { font-size: 0.85rem; }
.policy-group-remove { display: inline-grid; width: 2.375rem; place-items: center; padding: 0; }
.policy-group-error { margin-top: 0.45rem; }
.policy-target-group-body { margin: 0.55rem 0 0; }
.policy-target-group-body-muted { color: var(--bs-secondary-color); font-size: 0.85rem; }
.policy-target-ports-label { margin-bottom: 0.35rem; color: var(--bs-secondary-color); font-size: 0.72rem; font-weight: 400; }
.policy-port-grid { display: flex; flex-wrap: wrap; gap: 0.45rem; align-items: center; }
.policy-port-cell { display: flex; flex-direction: column; gap: 0.15rem; min-width: 0; }
.policy-port-chip { display: inline-flex; align-items: center; gap: 0.05rem; min-height: 1.9rem; padding: 0 0.1rem 0 0.55rem; border: 1px solid var(--bs-border-color); border-radius: 6px; background: var(--bs-body-bg); }
.policy-port-chip:focus-within { border-color: var(--bs-primary); }
.policy-port-chip.is-invalid { border-color: var(--bs-form-invalid-border-color, var(--bs-danger)); }
.policy-port-from, .policy-port-to { width: 3.2rem; min-height: 1.75rem; padding: 0; border: 0; background: transparent; color: var(--bs-body-color); font-size: 0.78rem; appearance: textfield; -moz-appearance: textfield; }
.policy-port-from:focus, .policy-port-to:focus { outline: none; box-shadow: none; }
.policy-port-from::-webkit-outer-spin-button, .policy-port-from::-webkit-inner-spin-button, .policy-port-to::-webkit-outer-spin-button, .policy-port-to::-webkit-inner-spin-button { -webkit-appearance: none; margin: 0; }
.policy-port-dash { align-self: center; color: var(--bs-secondary-color); font-weight: 600; }
.policy-port-remove { display: inline-grid; width: 1.35rem; min-height: 1.6rem; place-items: center; padding: 0; border: 0; border-radius: 4px; background: transparent; color: var(--bs-secondary-color); font-size: 0.95rem; line-height: 1; }
.policy-port-remove:hover { color: var(--bs-danger-text-emphasis); background: var(--bs-danger-bg-subtle); }
.policy-port-remove:focus-visible { outline: 2px solid var(--bs-primary); outline-offset: 1px; }
.policy-port-error { font-size: 0.78rem; }
.policy-group-icmp { display: flex; align-items: center; gap: 0.35rem; margin-top: 0.5rem; color: var(--bs-success-text-emphasis); font-size: 0.72rem; }
.policy-port-add, .policy-port-add-range { white-space: nowrap; }
.preview-stale { opacity: 0.65; }
.empty-rules { margin-top: 0.75rem; padding: 0.7rem 0.8rem; border-left: 3px solid var(--bs-warning); background: var(--bs-warning-bg-subtle); color: var(--bs-warning-text-emphasis); font-size: 0.85rem; }
.empty-rules-muted { border-left-color: var(--bs-secondary-color); background: var(--bs-secondary-bg); color: var(--bs-secondary-color); }
.preview-panel { padding: 1rem; color: var(--bs-body-color); border: 1px solid var(--bs-border-color); border-radius: 7px; background: var(--bs-tertiary-bg); }
.preview-heading { display: flex; align-items: center; justify-content: space-between; gap: 0.75rem; color: var(--bs-emphasis-color); font-size: 0.88rem; }
.preview-heading strong { margin-left: 0.45rem; }
.preview-heading code { overflow-wrap: anywhere; color: var(--bs-secondary-color); font-size: 0.7rem; text-align: right; }
.preview-hash { display: inline-flex; align-items: center; gap: 0.5rem; }
.preview-hash code { font-size: 0.72rem; }
.policy-diff { color: var(--bs-secondary-color); }
.preview-description { margin: 0.45rem 0 0.75rem; color: var(--bs-secondary-color); font-size: 0.8rem; }
.policy-checks { display: grid; gap: 0.4rem; padding: 0.7rem; color: var(--bs-body-color); border: 1px solid var(--bs-border-color); border-radius: 6px; background: var(--bs-body-bg); }
.policy-group-summary { display: grid; gap: 0.4rem; padding: 0.7rem; border: 1px solid var(--bs-border-color); border-radius: 6px; background: var(--bs-body-bg); font-size: 0.8rem; }
.policy-group-summary-row { display: flex; flex-wrap: wrap; align-items: center; gap: 0.45rem; }
.policy-group-summary-row code { overflow-wrap: anywhere; color: var(--bs-emphasis-color); }
.ruleset-preview { max-height: 260px; overflow: auto; padding: 0.75rem; color: var(--bs-body-color); border: 1px solid var(--bs-border-color); border-radius: 4px; background: var(--bs-body-bg); font-size: 0.75rem; white-space: pre-wrap; }
.policy-history { padding-top: 1rem; border-top: 1px solid var(--bs-border-color); }
.policy-history h6 { color: var(--bs-emphasis-color); }
.policy-history-entry { border-bottom: 1px solid var(--bs-border-color); }
.policy-history-row { display: flex; align-items: center; gap: 0.5rem; padding: 0.7rem 0; color: var(--bs-body-color); font-size: 0.8rem; }
.policy-history-row code { min-width: 0; overflow: hidden; color: var(--bs-secondary-color); text-overflow: ellipsis; white-space: nowrap; }
.policy-history-row code { flex: 1; }
.policy-history-actor { max-width: 14rem; overflow: hidden; text-overflow: ellipsis; }
.policy-history-snapshot { display: grid; gap: 0.55rem; margin: 0 0 0.75rem; padding: 0.75rem; border: 1px solid var(--bs-border-color); border-radius: 6px; background: var(--bs-body-bg); font-size: 0.8rem; }
.policy-history-mode { display: flex; flex-wrap: wrap; align-items: center; gap: 0.45rem; color: var(--bs-secondary-color); }
.policy-history-mode > i { color: var(--bs-primary); }
.policy-history-rules { display: grid; gap: 0.35rem; }
.policy-history-rule { display: flex; flex-wrap: wrap; align-items: center; gap: 0.45rem; padding-top: 0.45rem; border-top: 1px solid var(--bs-border-color); }
.policy-history-rule code { overflow-wrap: anywhere; color: var(--bs-emphasis-color); }
.policy-history-status { flex: 0 0 auto; font-weight: 600; }
.policy-history-status-success { color: var(--bs-success-text-emphasis); }
.policy-history-status-warning { color: var(--bs-warning-text-emphasis); }
.policy-history-status-danger { color: var(--bs-danger-text-emphasis); }
.policy-footer { border-top: 1px solid var(--bs-border-color); }
.policy-danger-zone { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 1rem; padding: 1rem; border: 1px solid var(--bs-danger-border-subtle); border-radius: 7px; background: var(--bs-danger-bg-subtle); }
.policy-danger-copy { flex: 1 1 320px; min-width: 0; }
.policy-danger-title { color: var(--bs-danger-text-emphasis); font-weight: 600; }
.ruleset-controls .btn-link { font-size: 0.78rem; text-decoration: none; }
.network-policy-workbench:focus { outline: none; }
.policy-target-summary-grid { display: grid; gap: 0.35rem; }
.policy-target-summary-row { display: flex; flex-wrap: wrap; align-items: baseline; gap: 0.5rem; font-size: 0.82rem; }
.policy-target-summary-row code { color: var(--bs-emphasis-color); }
.policy-effect-line { color: var(--bs-body-color); font-size: 0.82rem; line-height: 1.5; overflow-wrap: anywhere; }
.policy-effect-hint { color: var(--bs-secondary-color); font-size: 0.78rem; }

@keyframes policyDialogIn { from { opacity: 0; transform: translateY(8px) scale(0.96); } to { opacity: 1; transform: none; } }
@keyframes policyFadeIn { from { opacity: 0; } to { opacity: 1; } }
.network-policy-overlay { animation: policyFadeIn 160ms ease-out; }
.network-policy-workbench { animation: policyDialogIn 180ms ease-out; }
.policy-tab-panel { animation: policyFadeIn 120ms ease-out; }
@media (max-width: 768px) { .network-policy-overlay { padding: 0.5rem; } .policy-header { flex-wrap: wrap; } .policy-target { grid-template-columns: 1fr; gap: 0.85rem; } .policy-tabs { gap: 0.25rem; } .policy-tab { flex: 0 0 auto; } .policy-dest-input { flex-basis: 100%; max-width: none; } }
@media (max-width: 460px) { .network-policy-overlay { padding: 0; } .network-policy-workbench { min-height: 100%; border-radius: 0; } }
@media (prefers-reduced-motion: reduce) { .network-policy-overlay, .network-policy-workbench, .network-policy-workbench * { animation: none !important; transition: none !important; } }
</style>
