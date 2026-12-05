import React, { useEffect, useMemo, useState } from 'react';
import { useNotificationPreferences } from '../hooks/useNotificationPreferences';
import { useUpdateNotificationPreferences } from '../hooks/useUpdateNotificationPreferences';

const ENGAGEMENT_CATEGORY = {
	id: 'engagement',
	title: 'Engagement & Discussions',
	groups: [
		{
			id: 'engagement',
			items: [
				{ key: 'on_comment', label: 'New comment on your film', status: 'active' },
				{ key: 'on_like', label: 'New reactions to your film', status: 'active' },
				{ key: 'on_mention', label: 'When someone mentions you', status: 'active' },
				{ key: 'on_added_to_playlist', label: 'Your film is added to a playlist', status: 'active' },
				// The backend already sends on_reply; activate this row once comments can be replied to.
				{ label: 'Replies to your comment', status: 'coming_soon' },
			],
		},
	],
};

const IMPACT_REVIEWED_ITEM = {
	key: 'on_impact_reviewed',
	label: 'Impact you added was reviewed',
	description: 'Approved or not approved, with the reviewer\u2019s note if there is one.',
	status: 'active',
};

const IMPACT_THANKS_ITEM = {
	key: 'on_impact_thanked',
	label: 'Thanks for impact you added',
	description: 'When a filmmaker thanks you for adding impact.',
	status: 'active',
};

const IMPACT_OWNER_CATEGORY = {
	id: 'community-impact',
	title: 'Community Impact',
	groups: [
		{
			id: 'your-film',
			title: 'Your film',
			items: [
				{
					key: 'on_impact_added_to_film',
					label: 'Impact added to your film',
					description: 'Live or waiting for review, and when someone else\u2019s entry is approved.',
					status: 'active',
				},
				{
					key: 'on_impact_changed_on_film',
					label: 'Changes to impact on your film',
					description: 'When a Moderator or Curator edits an entry on your film.',
					status: 'active',
				},
			],
		},
		{
			id: 'impact-you-added',
			title: 'Impact story you added',
			items: [
				IMPACT_REVIEWED_ITEM,
				{
					key: 'on_impact_deleted',
					label: 'Impact you added was deleted',
					description: 'When a moderator deleted an impact that was previously approved',
					status: 'active',
				},
				IMPACT_THANKS_ITEM,
			],
		},
	],
};

// Admins and superadmins review impact rather than receive it, so their layout keeps only these rows.
const IMPACT_ADMIN_CATEGORY = {
	id: 'community-impact',
	title: 'Community Impact',
	groups: [
		{ id: 'impact-you-added', title: 'Impact story you added', items: [IMPACT_REVIEWED_ITEM, IMPACT_THANKS_ITEM] },
	],
};

function getPreferenceCategories(isAdmin) {
	return [ENGAGEMENT_CATEGORY, isAdmin ? IMPACT_ADMIN_CATEGORY : IMPACT_OWNER_CATEGORY];
}

const ALL_KEYS = [
	...new Set(
		[ENGAGEMENT_CATEGORY, IMPACT_OWNER_CATEGORY, IMPACT_ADMIN_CATEGORY].flatMap((category) =>
			category.groups.flatMap((group) =>
				group.items.filter((i) => i.status === 'active' && i.key).map((i) => i.key)
			)
		)
	),
];

const CHANNEL_OPTIONS = [
	{ value: 'none', label: 'Off' },
	{ value: 'in_app', label: 'App', ariaLabel: 'In-App' },
	{ value: 'email', label: 'Email', ariaLabel: 'In-App + Email' },
];

function arePrefsEqual(a, b) {
	if (!a || !b) return false;
	return ALL_KEYS.every((key) => a[key] === b[key]);
}

function ComingSoonPill() {
	return (
		<span className="inline-flex min-h-[24px] items-center justify-self-start rounded-full bg-bg-surface-muted px-3 text-[11px] font-medium leading-[14px] tracking-normal text-text-muted">
			Coming soon
		</span>
	);
}

function PreferenceRow({ item, value, disabled, onChange }) {
	const isActive = item.status === 'active' && item.key;

	return (
		<div className="grid min-h-[24px] min-w-0 grid-cols-1 gap-2 pb-[1.3px] pt-[2.5px] sm:grid-cols-[minmax(0,1fr)_auto] sm:items-center">
			<span className="flex min-w-0 flex-col gap-[4px]">
				<span className="text-[13px] font-normal leading-[20px] tracking-normal text-text-subtle">
					{item.label}
				</span>
				{item.description ? (
					<span className="text-[10px] font-normal leading-[10px] tracking-normal text-text-muted sm:max-w-[209px]">
						{item.description}
					</span>
				) : null}
			</span>
			{isActive ? (
				<ChannelSegmentedControl label={item.label} value={value} disabled={disabled} onChange={onChange} />
			) : (
				<ComingSoonPill />
			)}
		</div>
	);
}

function ChannelSegmentedControl({ disabled, label, value, onChange }) {
	return (
		<div
			role="group"
			aria-label={`${label} notification channel`}
			className="grid w-[140px] max-w-full grid-cols-[0.7fr_0.75fr_1fr] overflow-hidden rounded-full border border-border bg-bg-surface-muted p-0.5"
		>
			{CHANNEL_OPTIONS.map((option) => {
				const isSelected = value === option.value;

				return (
					<button
						key={option.value}
						type="button"
						aria-pressed={isSelected}
						aria-label={option.ariaLabel ?? option.label}
						disabled={disabled}
						onClick={() => onChange(option.value)}
						className={`min-h-[24px] min-w-0 rounded-full border-0 px-1.5 text-[11px] font-medium leading-[14px] tracking-normal transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-ring-focus focus-visible:ring-offset-1 focus-visible:ring-offset-bg-surface disabled:cursor-not-allowed disabled:opacity-60 ${
							isSelected
								? 'bg-bg-primary text-text-on-primary'
								: 'bg-transparent text-text-subtle hover:bg-bg-surface hover:text-text'
						}`}
					>
						<span className="block truncate">{option.label}</span>
					</button>
				);
			})}
		</div>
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

	const [draft, setDraft] = useState(null);

	useEffect(() => {
		if (data && draft === null) setDraft(data);
	}, [data, draft]);

	const isDirty = useMemo(() => isDirtyState(draft, data), [draft, data]);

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

	if (!draft) return null;

	function clearSaveStatus() {
		if (isSuccess || isSaveError) reset();
	}

	function setPreferenceChannel(key, channel) {
		setDraft((prev) => ({
			...prev,
			[key]: channel,
		}));
		clearSaveStatus();
	}

	function handleSave(e) {
		e.preventDefault();
		if (!isDirty) return;
		const patch = {};
		ALL_KEYS.forEach((key) => {
			if (data[key] !== draft[key]) patch[key] = draft[key];
		});
		if (Object.keys(patch).length === 0) return;
		mutate(patch);
	}

	function handleReset() {
		setDraft(data);
		clearSaveStatus();
	}

	return (
		<form onSubmit={handleSave} className="flex flex-col gap-[26px]">
			<div className="flex flex-col gap-[8px]">
				<h2 className="m-0 font-heading text-[20px] font-medium leading-[24px] tracking-normal text-text-strong">
					Notification Preferences
				</h2>
				<p className="m-0 text-[14px] font-normal leading-[20px] tracking-normal text-text-subtle">
					Choose how you hear about activity on your films and in discussions. App shows it in your Cinemata
					notifications. Email sends it to your inbox as well.
				</p>
			</div>

			{getPreferenceCategories(Boolean(data.is_admin)).map((category, idx) => {
				const hasGroupTitles = category.groups.some((group) => group.title);
				// A legend sits outside the fieldset's flex gap, so titled groups set their own space below it.
				let groupsSpacing = '';
				if (hasGroupTitles) {
					groupsSpacing = category.groups.length > 1 ? 'mt-[16px] gap-[24px]' : 'mt-[8px]';
				}
				return (
					<React.Fragment key={category.id}>
						{idx > 0 && <div className="h-px bg-border-subtle" aria-hidden="true" />}
						<fieldset className="m-0 flex flex-col gap-[8px] border-0 p-0">
							<legend className="mb-0 p-0 text-[16px] font-normal leading-[24px] tracking-normal text-text">
								{category.title}
							</legend>
							<div className={`flex flex-col ${groupsSpacing}`}>
								{category.groups.map((group) => (
									<div
										key={group.id}
										role={group.title ? 'group' : undefined}
										aria-labelledby={group.title ? `notification-group-${group.id}` : undefined}
										className={`flex flex-col ${group.title ? 'gap-[6px]' : ''}`}
									>
										{group.title ? (
											<span
												id={`notification-group-${group.id}`}
												className="text-[10px] font-semibold uppercase leading-[10px] tracking-normal text-text-muted"
											>
												{group.title}
											</span>
										) : null}
										<div className="flex flex-col gap-[8px]">
											{group.items.map((item) => (
												<PreferenceRow
													key={item.label}
													item={item}
													value={item.key ? draft[item.key] : undefined}
													disabled={isPending}
													onChange={(channel) => setPreferenceChannel(item.key, channel)}
												/>
											))}
										</div>
									</div>
								))}
							</div>
						</fieldset>
					</React.Fragment>
				);
			})}

			<div className="flex flex-col gap-[14px]">
				<div className="h-px bg-border-subtle" aria-hidden="true" />
				<p className="m-0 text-[13px] font-normal leading-[20px] tracking-normal text-text-muted">
					Some updates are always sent by email, such as when your film is published or its visibility window
					ends.
				</p>
			</div>

			<div
				className={`items-center justify-end gap-3 pt-2 ${isDirty || isSaveError || isSuccess ? 'flex' : 'hidden'}`}
			>
				{isSaveError && (
					<span className="mr-auto text-xs text-text-danger">{saveError?.message ?? 'Save failed'}</span>
				)}
				{isSuccess && !isDirty && <span className="mr-auto text-xs text-text-subtle">Saved</span>}
				<button
					type="button"
					onClick={handleReset}
					disabled={!isDirty || isPending}
					className="border-0 bg-transparent p-0 text-sm text-text-link hover:text-text-link-hover hover:underline focus:outline-none focus-visible:ring-2 focus-visible:ring-ring-focus focus-visible:ring-offset-2 focus-visible:ring-offset-bg-surface disabled:cursor-not-allowed disabled:opacity-40"
				>
					Reset
				</button>
				<button
					type="submit"
					disabled={!isDirty || isPending}
					className="rounded-ds-4 border-0 bg-bg-primary px-[18px] py-[6px] text-[13px] font-medium leading-5 tracking-normal text-text-on-primary transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-ring-focus focus-visible:ring-offset-2 focus-visible:ring-offset-bg-surface disabled:cursor-not-allowed disabled:opacity-40"
				>
					{isPending ? 'Saving…' : 'Save changes'}
				</button>
			</div>
		</form>
	);
}

function isDirtyState(draft, data) {
	if (!draft || !data) return false;
	return !arePrefsEqual(draft, data);
}
