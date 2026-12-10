<script setup>
import {ref} from "vue";
import LocaleText from "@/components/text/localeText.vue";
import {GetLocale} from "@/utilities/locale.js";

const props = defineProps({
	icon: String,
	title: String
})
const emit = defineEmits(["click"])

const show = ref(false)

</script>

<template>
	<a class="dropdown-item text-center px-0 rounded-3 position-relative" role="button"
	   tabindex="0"
	   :aria-label="GetLocale(title)"
	   @mouseenter="show = true"
	   @mouseleave="show = false"
	   @focus="show = true"
	   @blur="show = false"
	   @keydown.enter.prevent="emit('click')"
	   @keydown.space.prevent="emit('click')"
	   @click="emit('click')">
		<i class="me-auto bi" :class="icon" aria-hidden="true"></i>
		<Transition name="zoomReversed">
			<span
				v-if="show"
				class="position-absolute d-block p-1 px-2 bg-body text-body rounded-3 border shadow">
			<small aria-hidden="true">
				<LocaleText :t="title"></LocaleText>
			</small>
		</span>
		</Transition>
	</a>
</template>

<style scoped>
span{
	top: -34px;
	left: 0;
}
</style>