import React, { useState } from 'react';
import { CheckboxButton } from '../../shared/components/CheckboxButton';
import { useNotificationPreferences } from '../hooks/useNotificationPreferences';
import { useUpdateNotificationPreferences } from '../hooks/useUpdateNotificationPreferences';

// Every other delivery channel needs the in-app notification, so its column turns the whole type on or off.
const IN_APP = 'in_app';

function savedChoice(type) {
	return {
		enabled: type.channels.length > 0 || !type.user_can_disable,
		extras: type.channels.filter((channel) => channel !== IN_APP),
	};
}

function deliveryChannelsOf(choice, deliveryChannels) {
	if (!choice.enabled) return [];
	return deliveryChannels
		.map((channel) => channel.key)
		.filter((key) => key === IN_APP || choice.extras.includes(key));
}

function sameChannels(a, b) {
	return a.length === b.length && a.every((channel, i) => channel === b[i]);
}

// "App is always on", or "App and Email are always on", for a type the user cannot change.
function alwaysOnText(type, deliveryChannels) {
	const labels = deliveryChannels.filter((channel) => type.channels.includes(channel.key)).map((c) => c.label);
	if (labels.length === 1) return `${labels[0]} is always on`;
	return `${labels.slice(0, -1).join(', ')} and ${labels.at(-1)} are always on`;
}

function DeliveryChannelCell({ label, checked, disabled, onChange }) {
	return (
		<CheckboxButton
			aria-label={label}
			checked={checked}
			disabled={disabled}
			onChange={onChange}
			className="min-h-[44px] w-[52px] shrink-0 justify-center sm:w-[60px]"
			controlClassName="box-border border border-solid border-border-strong peer-checked:border-bg-control-checked"
		/>
	);
}

export function NotificationPreferencesForm() {
	const { data, isLoading, isError, error } = useNotificationPreferences();
	const {
		mutate,
		isPending,
		isSuccess,
		isError: isSaveError,
		error: saveError,
		reset,
	} = useUpdateNotificationPreferences();

	// Only the types the user changed since the last save; everything else shows the server's answer.
	const [edits, setEdits] = useState({});

	if (isLoading) {
		return <p className="px-4 py-8 text-center text-[14px] leading-5 text-text-subtle">Loading…</p>;
	}

	if (isError) {
		return (
			<p className="px-4 py-8 text-center text-[14px] leading-5 text-text-subtle">
				Failed to load preferences: {error?.message ?? 'unknown error'}
			</p>
		);
	}

	if (!data) return null;

	const deliveryChannels = data.delivery_channels;
	const inApp = deliveryChannels.find((channel) => channel.key === IN_APP);
	const extraChannels = deliveryChannels.filter((channel) => channel.key !== IN_APP);
	const types = data.categories.flatMap((category) => category.types);

	const choiceFor = (type) => edits[type.key] ?? savedChoice(type);
	const changed = {};
	types.forEach((type) => {
		const channels = deliveryChannelsOf(choiceFor(type), deliveryChannels);
		if (!sameChannels(channels, type.channels)) changed[type.key] = channels;
	});
	const changeCount = Object.keys(changed).length;
	const isDirty = changeCount > 0;

	function updateChoice(type, change) {
		const choice = choiceFor(type);
		const next = { ...choice, ...change(choice) };
		// A type changed back to what the server has drops its draft, so a refetch shows the server's answer.
		const matchesServer = sameChannels(deliveryChannelsOf(next, deliveryChannels), type.channels);
		setEdits((prev) => {
			const { [type.key]: _dropped, ...rest } = prev;
			return matchesServer ? rest : { ...rest, [type.key]: next };
		});
		if (isSuccess || isSaveError) reset();
	}

	function handleSave(e) {
		e.preventDefault();
		if (!isDirty) return;
		mutate({ channels_by_type: changed }, { onSuccess: () => setEdits({}) });
	}

	function handleReset() {
		setEdits({});
		if (isSuccess || isSaveError) reset();
	}

	return (
		<form onSubmit={handleSave} className="flex flex-col gap-[18px]">
			<div className="flex flex-col gap-[8px]">
				<h2 className="m-0 font-heading text-[20px] font-medium leading-[24px] tracking-normal text-text-strong">
					Notification Preferences
				</h2>
				<p className="m-0 text-[14px] font-normal leading-[20px] tracking-normal text-text-subtle">
					Choose how you hear about activity on your films and in discussions. App shows it in your Cinemata
					notifications. Email sends it to your inbox as well.
				</p>
			</div>

			<div className="-mx-1 overflow-x-auto px-1">
				<div className="flex flex-col">
					<div
						aria-hidden="true"
						className="flex items-end border-0 border-b-2 border-solid border-border-subtle pb-2"
					>
						<span className="sticky left-0 z-[1] min-w-[150px] flex-1 bg-bg-surface text-[12px] font-semibold uppercase leading-4 tracking-[0.04em] text-text-muted sm:min-w-[160px]">
							Notification
						</span>
						{deliveryChannels.map((channel) => (
							<span
								key={channel.key}
								className="w-[52px] shrink-0 text-center text-[12px] font-semibold uppercase leading-4 tracking-[0.04em] text-text-muted sm:w-[60px]"
							>
								{channel.label}
							</span>
						))}
					</div>

					{data.categories.map((category) => (
						<fieldset key={category.key} className="m-0 flex min-w-0 flex-col border-0 p-0">
							<legend className="m-0 w-full px-0 pb-[6px] pt-[14px]">
								<span className="block text-[16px] font-normal leading-6 tracking-normal text-text">
									{category.label}
								</span>
							</legend>
							{category.types.map((type) => {
								const choice = choiceFor(type);
								const locked = !type.user_can_disable;
								return (
									<div
										key={type.key}
										className="flex min-h-[52px] items-center border-0 border-t border-solid border-border-subtle sm:min-h-[44px]"
									>
										<span className="sticky left-0 z-[1] flex min-w-[150px] flex-1 flex-col bg-bg-surface py-1 pr-2 sm:min-w-[160px]">
											<span className="text-[13px] leading-5 tracking-normal text-text-subtle">
												{type.label}
											</span>
											{locked && (
												<span className="text-[12px] leading-4 text-text-muted">
													{alwaysOnText(type, deliveryChannels)}
												</span>
											)}
										</span>
										{inApp && (
											<DeliveryChannelCell
												label={`${inApp.label} for ${type.label}`}
												checked={choice.enabled}
												disabled={locked || isPending}
												onChange={() =>
													updateChoice(type, (prev) => ({ enabled: !prev.enabled }))
												}
											/>
										)}
										{extraChannels.map((channel) => (
											<DeliveryChannelCell
												key={channel.key}
												label={`${channel.label} for ${type.label}`}
												checked={choice.enabled && choice.extras.includes(channel.key)}
												disabled={locked || !choice.enabled || isPending}
												onChange={() =>
													updateChoice(type, (prev) => ({
														extras: prev.extras.includes(channel.key)
															? prev.extras.filter((key) => key !== channel.key)
															: [...prev.extras, channel.key],
													}))
												}
											/>
										))}
									</div>
								);
							})}
						</fieldset>
					))}
				</div>
			</div>

			{(isDirty || isSaveError || (isSuccess && !isDirty)) && (
				<div className="flex flex-wrap items-center justify-end gap-x-4 gap-y-3 border-0 border-t border-solid border-border-subtle pt-[14px]">
					{isSaveError && (
						<span role="alert" className="mr-auto text-xs text-text-danger">
							{saveError?.message ?? 'Save failed'}
						</span>
					)}
					{!isSaveError && isDirty && (
						<span role="status" className="mr-auto text-xs text-text-muted">
							{changeCount === 1 ? '1 unsaved change' : `${changeCount} unsaved changes`}
						</span>
					)}
					{isSuccess && !isDirty && (
						<span role="status" className="mr-auto text-xs text-text-success">
							Saved
						</span>
					)}
					<button
						type="button"
						onClick={handleReset}
						disabled={!isDirty || isPending}
						className="min-h-[44px] border-0 bg-transparent px-1 text-sm text-text-link hover:text-text-link-hover hover:underline focus:outline-none focus-visible:ring-2 focus-visible:ring-ring-focus focus-visible:ring-offset-2 focus-visible:ring-offset-bg-surface disabled:cursor-not-allowed disabled:opacity-40 sm:min-h-[32px]"
					>
						Reset
					</button>
					<button
						type="submit"
						disabled={!isDirty || isPending}
						className="min-h-[44px] rounded-ds-4 border-0 bg-bg-primary px-[18px] text-[13px] font-medium leading-5 tracking-normal text-text-on-primary transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-ring-focus focus-visible:ring-offset-2 focus-visible:ring-offset-bg-surface disabled:cursor-not-allowed disabled:opacity-40 sm:min-h-[32px]"
					>
						{isPending ? 'Saving…' : 'Save changes'}
					</button>
				</div>
			)}
		</form>
	);
}
