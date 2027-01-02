<script lang="ts">
  import { Select } from 'bits-ui';
  import { ChevronDown } from '@lucide/svelte';

  type Option = { value: string; label: string };

  type Props = {
    options: Option[];
    value?: string;
    id?: string;
    ariaLabel?: string;
    disabled?: boolean;
    placeholder?: string;
    onchange?: (value: string) => void;
    class?: string;
  };

  let {
    options,
    value = $bindable(''),
    id,
    ariaLabel,
    disabled = false,
    placeholder = 'Select…',
    onchange,
    class: className = '',
  }: Props = $props();

  // Fall back to raw value or placeholder so unknown values stay visible.
  const selected = $derived(
    options.find((option) => option.value === value)?.label ?? (value || placeholder),
  );
</script>

<div class={className}>
  <Select.Root
    type="single"
    bind:value
    items={options}
    {disabled}
    onValueChange={(next) => onchange?.(next)}
  >
    <Select.Trigger
      {id}
      aria-label={ariaLabel}
      class="flex h-8 w-full cursor-pointer items-center justify-between gap-1.5 rounded-md border border-input bg-background px-2.5 text-xs text-foreground transition-colors hover:border-foreground/30 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50"
    >
      <span class="truncate">{selected}</span>
      <ChevronDown class="size-3.5 shrink-0 text-muted-foreground" />
    </Select.Trigger>
    <Select.Portal>
      <Select.Content
        sideOffset={4}
        class="z-[70] max-h-64 min-w-[var(--bits-select-anchor-width)] overflow-y-auto rounded-md border border-input bg-card p-1 shadow-lg"
      >
        <Select.Viewport>
          {#each options as option (option.value)}
            <Select.Item
              value={option.value}
              label={option.label}
              class="cursor-pointer rounded-sm px-2.5 py-1.5 text-xs text-muted-foreground outline-none select-none data-[highlighted]:bg-accent data-[highlighted]:text-accent-foreground data-[selected]:font-medium data-[selected]:text-foreground"
            >
              {option.label}
            </Select.Item>
          {/each}
        </Select.Viewport>
      </Select.Content>
    </Select.Portal>
  </Select.Root>
</div>
