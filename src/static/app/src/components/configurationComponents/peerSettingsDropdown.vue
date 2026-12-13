<script>
import {fetchGet, fetchPost} from "@/utilities/fetch.js";
import {DashboardConfigurationStore} from "@/stores/DashboardConfigurationStore.js";
import LocaleText from "@/components/text/localeText.vue";
import PeerSettingsDropdownTool
	from "@/components/configurationComponents/peerSettingsDropdownComponents/peerSettingsDropdownTool.vue";
import PeerTagSelectDropdown
	from "@/components/configurationComponents/peerSettingsDropdownComponents/peerTagSelectDropdown.vue";
import {onMounted, nextTick} from "vue";

export default {
	name: "peerSettingsDropdown",
	components: {PeerTagSelectDropdown, PeerSettingsDropdownTool, LocaleText},
	setup(){
		const dashboardStore = DashboardConfigurationStore()
		return {dashboardStore}
	},
	props: {
		Peer: Object, ConfigurationInfo: Object, dropup: Boolean
	},
	data(){
		return{
			deleteBtnDisabled: false,
			restrictBtnDisabled: false,
			allowAccessBtnDisabled: false,
			confirmDelete: false,
			height: 0
		}
	},
	mounted() {
		this.height = document.querySelector("#peerDropdown").clientHeight
	},
	methods: {
		downloadPeer(){
			fetchGet("/api/downloadPeer/"+this.$route.params.id, {
				id: this.Peer.id
			}, (res) => {
				if (res.status){
					const blob = new Blob([res.data.file], { type: "text/conf" });
					const jsonObjectUrl = URL.createObjectURL(blob);
					const filename = `${res.data.fileName}.conf`;
					const anchorEl = document.createElement("a");
					anchorEl.href = jsonObjectUrl;
					anchorEl.download = filename;
					anchorEl.click();
					this.dashboardStore.newMessage("WGDashboard", "Peer download started", "success")
				}else{
					this.dashboardStore.newMessage("Server", res.message, "danger")
				}
			})
		},
		downloadQRCode(emit){
			fetchGet("/api/downloadPeer/"+this.$route.params.id, {
				id: this.Peer.id
			}, (res) => {
				if (res.status){
					this.$emit(emit, res.data.file)					
				}else{
					this.dashboardStore.newMessage("Server", res.message, "danger")
				}
			})
		},
		deletePeer(){
			this.deleteBtnDisabled = true
			fetchPost(`/api/deletePeers/${this.$route.params.id}`, {
				peers: [this.Peer.id]
			}, (res) => {
				this.dashboardStore.newMessage("Server", res.message, res.status ? "success":"danger")
				this.$emit("refresh")
				this.deleteBtnDisabled = false
			})
		},
		restrictPeer(){
			this.restrictBtnDisabled = true
			fetchPost(`/api/restrictPeers/${this.$route.params.id}`, {
				peers: [this.Peer.id]
			}, (res) => {
				this.dashboardStore.newMessage("Server", res.message, res.status ? "success":"danger")
				this.$emit("refresh")
				this.restrictBtnDisabled = false
			})
		},
		allowAccessPeer(){
			this.allowAccessBtnDisabled = true
			fetchPost(`/api/allowAccessPeers/${this.$route.params.id}`, {
				peers: [this.Peer.id]
			}, (res) => {
				this.dashboardStore.newMessage("Server", res.message, res.status ? "success":"danger")
				this.$emit("refresh")
				this.allowAccessBtnDisabled = false
			})
		},
		openDeleteConfirmation(){
			this.confirmDelete = true
			// The Delete item is removed by v-if, so move focus into the
			// confirmation instead of losing it
			nextTick(() => this.$refs.confirmDeleteNoBtn?.focus())
		},
		closeDeleteConfirmation(){
			this.confirmDelete = false
			nextTick(() => this.$refs.deleteBtn?.focus())
		},
		activateItem(event){
			// Keyboard activation for the role="button" anchors below, which
			// have no href and therefore no native Enter/Space handling
			if (!event.currentTarget.classList.contains('disabled')){
				event.currentTarget.click()
			}
		},
	}
}
</script>

<template>
	<ul
		:class="{'dropup': dropup}"
		class="dropdown-menu mt-2 shadow-lg d-block rounded-3" id="peerDropdown" style="max-width: 200px">
		<template v-if="!this.Peer.restricted">
			<template v-if="!this.confirmDelete">
				<template v-if="this.Peer.status === 'running'">
					<li style="font-size: 0.8rem; padding-left: var(--bs-dropdown-item-padding-x); padding-right: var(--bs-dropdown-item-padding-x);">
						<span class="text-body d-flex">
								<i class="bi bi-box-arrow-in-right" aria-hidden="true"></i>
								<span class="ms-auto">
									{{this.Peer.endpoint}}
								</span>
						</span>
					</li>
					<li><hr class="dropdown-divider"></li>
				</template>
				<template v-if="!this.Peer.private_key">
					<li>
						<small class="w-100 dropdown-item text-muted"
						       style="white-space: break-spaces; font-size: 0.7rem">
							<LocaleText t="Download & QR Code is not available due to no private key set for this peer"></LocaleText>
						</small>
					</li>
				</template>
				<template v-else>
					<li>
						<div class="text-center text-muted">
							
						</div>
						<div class="d-flex" style="padding-left: var(--bs-dropdown-item-padding-x); padding-right: var(--bs-dropdown-item-padding-x);">
							<PeerSettingsDropdownTool icon="bi-download" 
							                          title="Download"
							                          @click="this.downloadPeer()"></PeerSettingsDropdownTool>
							<PeerSettingsDropdownTool icon="bi-qr-code" 
							                          title="QR Code"
							                          @click="this.$emit('qrcode')"></PeerSettingsDropdownTool>
							<PeerSettingsDropdownTool icon="bi-body-text" 
							                          title="Configuration File"
							                          @click="this.$emit('configurationFile')"></PeerSettingsDropdownTool>
							<PeerSettingsDropdownTool icon="bi-share" 
							                          title="Share Peer"
							                          @click="this.$emit('share')"></PeerSettingsDropdownTool>
						</div>
					</li>
				</template>
				<li><hr class="dropdown-divider"></li>
				<li>
					<a class="dropdown-item d-flex" role="button" tabindex="0"
					   @keydown.enter.prevent="activateItem"
					   @keydown.space.prevent="activateItem"
					   @click="this.$emit('setting')"
					>
						<i class="me-auto bi bi-pen" aria-hidden="true"></i> <LocaleText t="Peer Settings"></LocaleText>
					</a>
				</li>
				<li>
					<a class="dropdown-item d-flex" role="button" tabindex="0"
					   @keydown.enter.prevent="activateItem"
					   @keydown.space.prevent="activateItem"
					   @click="this.$emit('jobs')"
					>
						<i class="me-auto bi bi-app-indicator" aria-hidden="true"></i> <LocaleText t="Schedule Jobs"></LocaleText>
					</a>
				</li>
				<li>
					<a class="dropdown-item d-flex" role="button" tabindex="0"
					   @keydown.enter.prevent="activateItem"
					   @keydown.space.prevent="activateItem"
					   @click="this.$emit('assign')"
					>
						<i class="me-auto bi bi-diagram-2" aria-hidden="true"></i> <LocaleText t="Assign Peer"></LocaleText>
					</a>
				</li>
				<li class="dropdown dropstart">
					<a class="dropdown-item d-flex " role="button" tabindex="0"
					   @keydown.enter.prevent="activateItem"
					   @keydown.space.prevent="activateItem"
					   data-bs-auto-close="outside"
					   data-bs-toggle="dropdown"

					>
						<i class="me-auto bi bi-tag" aria-hidden="true"></i> <LocaleText t="Tag Peer"></LocaleText>
					</a>
					<PeerTagSelectDropdown
						@update="this.$emit('refresh')"
						:Peer="Peer" :ConfigurationInfo="ConfigurationInfo"></PeerTagSelectDropdown>
				</li>
				<li><hr class="dropdown-divider"></li>
				<li>
					<a class="dropdown-item d-flex text-warning"
					   @click="this.restrictPeer()"
					   :class="{disabled: this.restrictBtnDisabled}"
					   role="button" tabindex="0"
					   @keydown.enter.prevent="activateItem"
					   @keydown.space.prevent="activateItem">
						<i class="me-auto bi bi-lock" aria-hidden="true"></i>
						<LocaleText t="Restrict Access" v-if="!this.restrictBtnDisabled"></LocaleText>
						<LocaleText t="Restricting..." v-else></LocaleText>

					</a>
				</li>
				<li>
					<a class="dropdown-item d-flex fw-bold text-danger"
					   ref="deleteBtn"
					   @click="this.openDeleteConfirmation()"
					   :class="{disabled: this.deleteBtnDisabled}"
					   role="button" tabindex="0"
					   @keydown.enter.prevent="activateItem"
					   @keydown.space.prevent="activateItem">
						<i class="me-auto bi bi-trash" aria-hidden="true"></i>
						<LocaleText t="Delete" v-if="!this.deleteBtnDisabled"></LocaleText>
						<LocaleText t="Deleting..." v-else></LocaleText>
					</a>
				</li>
			</template>
			<template v-else>
				<li class="confirmDelete">
					<p style="white-space: break-spaces" class="mb-2 d-block fw-bold">
						<LocaleText t="Are you sure to delete this peer?"></LocaleText>
					</p>
					<div class="d-flex w-100 gap-2">
						<button
							@click="this.deletePeer()"
							:disabled="this.deleteBtnDisabled"
							class="flex-grow-1 ms-auto btn btn-sm bg-danger">
							<LocaleText t="Yes"></LocaleText>
						</button>
						<button
							:disabled="this.deleteBtnDisabled"
							ref="confirmDeleteNoBtn"
							@click="this.closeDeleteConfirmation()"
							class="flex-grow-1 btn btn-sm bg-secondary-subtle text-secondary-emphasis border border-secondary-subtle">
							<LocaleText t="No"></LocaleText>
						</button>
						
					</div>
				</li>
			</template>
		</template>
		<template v-else>
			<li>
				<a class="dropdown-item d-flex text-warning"

				   @click="this.allowAccessPeer()"
				   :class="{disabled: this.allowAccessBtnDisabled}"
				   role="button" tabindex="0"
					   @keydown.enter.prevent="activateItem"
					   @keydown.space.prevent="activateItem">
					<i class="me-auto bi bi-unlock" aria-hidden="true"></i>
					<LocaleText t="Allow Access" v-if="!this.allowAccessBtnDisabled"></LocaleText>
					<LocaleText t="Allowing Access..." v-else></LocaleText>
				</a>
			</li>
		</template>
	</ul>
</template>

<style scoped>
.dropdown-menu{
	right: 0;
	min-width: 200px;
}

.dropdown-menu.dropup{
	bottom: 100%;
}

.dropdown-item.disabled, .dropdown-item:disabled{
	opacity: 0.7;
}

.confirmDelete{
	padding: var(--bs-dropdown-item-padding-y) var(--bs-dropdown-item-padding-x);
}
</style>