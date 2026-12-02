WITH targets AS (
  SELECT DISTINCT ON (a.id) a.id AS action_id, c.id AS calendar_id
  FROM public.app_growth_strategy_actions a
  JOIN public.app_growth_strategy_action_calendar c ON c.strategy_id=a.strategy_id
    AND c.workspace_id=a.workspace_id
    AND (
      c.action_id=a.id OR (c.action_id IS NULL AND
        (c.payload#>>'{action,id}'=a.id::text OR c.action_ids ? a.id::text))
    )
  WHERE a.strategy_id=$1::uuid AND a.workspace_id=$2::uuid AND a.id=ANY($3::uuid[])
    AND lower(COALESCE(c.payload->>'kind','')) <> 'adaptive_checkpoint'
    AND c.status='scheduled' AND c.planned_for > now() AND c.triggered_at IS NULL
    AND NOT EXISTS (SELECT 1 FROM public.post_requests r WHERE r.id=c.request_id AND r.deleted_at IS NULL)
    AND NOT EXISTS (
      SELECT 1 FROM public.app_growth_strategy_action_calendar existing
      WHERE existing.strategy_id=a.strategy_id AND existing.action_id=a.id AND existing.id<>c.id
        AND (lower(existing.status) IN ('processing','generating','generated','done','published','approved','completed','success','succeeded')
             OR EXISTS (SELECT 1 FROM public.post_requests r WHERE r.id=existing.request_id AND r.deleted_at IS NULL))
    )
    AND CASE
      WHEN lower(COALESCE(c.payload->>'generation_required',c.payload#>>'{ai_calendar,generation_required}',''))
        IN ('false','f','0','no','off') THEN false
      WHEN lower(COALESCE(c.payload->>'generation_required',c.payload#>>'{ai_calendar,generation_required}',''))
        IN ('true','t','1','yes','on') THEN true
      ELSE COALESCE(NULLIF(c.payload#>>'{ai_calendar,schedule_kind}',''), 'publishable_content')='publishable_content'
    END
  ORDER BY a.id,c.planned_for,c.id
), moved AS (
  UPDATE public.app_growth_strategy_action_calendar c
  SET planned_for=now(), updated_at=now(),
      payload=COALESCE(c.payload,'{}'::jsonb) || jsonb_build_object(
        'generation_required',true,'requires_post_generation',true,'ai_calendar',
        COALESCE(c.payload->'ai_calendar','{}'::jsonb) ||
        jsonb_build_object('planned_for',now(),'generation_planned_for',now()))
  FROM targets t
  WHERE c.id=t.calendar_id AND c.status='scheduled' AND c.planned_for > now()
    AND c.triggered_at IS NULL
    AND NOT EXISTS (SELECT 1 FROM public.post_requests r WHERE r.id=c.request_id AND r.deleted_at IS NULL)
  RETURNING t.action_id, c.id AS calendar_id, c.planned_for
), updated_actions AS (
  UPDATE public.app_growth_strategy_actions a
  SET kpi=COALESCE(a.kpi,'{}'::jsonb) || jsonb_build_object('calendar',
        COALESCE(a.kpi->'calendar','{}'::jsonb) ||
        jsonb_build_object('calendar_id',m.calendar_id::text,'planned_for',m.planned_for,'generation_planned_for',m.planned_for)),
      updated_at=now()
  FROM moved m
  WHERE a.id=m.action_id
)
SELECT count(*)::int FROM moved;
