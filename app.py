import streamlit as st
import pandas as pd
import re

st.title("SQL to Data Lineage Documentation Generator")

sql_input = st.text_area("Paste your SQL here", height=300)
sql_filename = st.text_input("SQL File Name (for JOB NAME column)", value="script.sql")


def clean_sql(sql):
    sql = sql.replace('\r\n', '\n').replace('\r', '\n')
    sql = re.sub(r'/\*.*?\*/', '', sql, flags=re.DOTALL)
    sql = re.sub(r'^\s*(set|exec)\b.*$', '', sql, flags=re.IGNORECASE | re.MULTILINE)
    sql = re.sub(r'^\s*define\b.*$', '', sql, flags=re.IGNORECASE | re.MULTILINE)
    return sql


def split_top_level(text, delimiter):
    parts, depth, current, i = [], 0, [], 0
    while i < len(text):
        ch = text[i]
        if ch == '(':
            depth += 1; current.append(ch)
        elif ch == ')':
            depth -= 1; current.append(ch)
        elif text[i:i+len(delimiter)].upper() == delimiter.upper() and depth == 0:
            parts.append(''.join(current)); current = []; i += len(delimiter); continue
        else:
            current.append(ch)
        i += 1
    if current:
        parts.append(''.join(current))
    return parts


def extract_create_blocks(sql):
    blocks, covered = [], set()
    # Pattern A: CREATE TABLE x AS (SELECT ...)
    for m in re.finditer(r'create\s+table\s+([\w$]+)\.([\w$&]+)\s+as\s*\(', sql, re.IGNORECASE):
        paren = m.end() - 1
        depth, pos = 0, paren
        while pos < len(sql):
            if sql[pos] == '(': depth += 1
            elif sql[pos] == ')':
                depth -= 1
                if depth == 0: break
            pos += 1
        schema, table = m.group(1).upper(), m.group(2).upper()
        blocks.append({'target_schema': schema, 'target_table': table,
                       'inner_sql': sql[paren+1:pos].strip()})
        covered.add((schema, table))
    # Pattern B: CREATE TABLE x AS\nSELECT ... ; (no wrapping parens)
    for m in re.finditer(r'create\s+table\s+([\w$]+)\.([\w$&]+)\s+as\s+select\b', sql, re.IGNORECASE):
        schema, table = m.group(1).upper(), m.group(2).upper()
        if (schema, table) in covered:
            continue
        inner_start = m.start() + sql[m.start():].lower().index('select')
        semi = sql.find(';', inner_start)
        inner_sql = sql[inner_start:semi].strip() if semi != -1 else sql[inner_start:].strip()
        blocks.append({'target_schema': schema, 'target_table': table, 'inner_sql': inner_sql})
        covered.add((schema, table))
    return blocks


def extract_join_clauses(text):
    joins = re.findall(
        r'(?:left\s+join|inner\s+join|right\s+join|(?<!\w)join\b)\s+.*?(?=(?:left\s+join|inner\s+join|right\s+join|(?<!\w)join\b|where\b|group\s+by\b|$))',
        text, re.IGNORECASE | re.DOTALL)
    return '\n'.join(j.strip() for j in joins if j.strip())


def detect_union_from(inner_sql):
    fm = re.search(r'\bfrom\b', inner_sql, re.IGNORECASE)
    if not fm:
        return False, [], "", ""
    from_body = inner_sql[fm.end():].strip()
    if not from_body.startswith('('):
        return False, [], "", ""
    depth, pos = 0, 0
    for i, ch in enumerate(from_body):
        if ch == '(': depth += 1
        elif ch == ')':
            depth -= 1
            if depth == 0: pos = i; break
    subquery = from_body[1:pos].strip()
    after    = from_body[pos+1:].strip()
    if not re.search(r'\bunion\b', subquery, re.IGNORECASE):
        return False, [], "", ""
    arms = re.split(r'\bunion\b(?:\s+all\b)?', subquery, flags=re.IGNORECASE)
    alias_m = re.match(r'\s*([\w$]+)', after)
    subq_alias = alias_m.group(1).upper() if alias_m else 'JOURNAL'
    return True, arms, subq_alias, extract_join_clauses(after)


def parse_union_arm(arm_sql):
    arm_sql = arm_sql.strip()
    sel_m = re.search(r'\bselect\b(.*?)\bfrom\b', arm_sql, re.IGNORECASE | re.DOTALL)
    if not sel_m:
        return []
    from_m = re.search(r'\bfrom\b\s+([\w$]+)\.([\w$]+)\s+([\w$]+)', arm_sql, re.IGNORECASE)
    arm_schema = from_m.group(1).upper() if from_m else ''
    arm_table  = from_m.group(2).upper() if from_m else ''
    arm_alias  = from_m.group(3).upper() if from_m else ''
    results = []
    for item in split_top_level(sel_m.group(1).strip(), ','):
        item = item.strip()
        if not item: continue
        am = re.search(r'\bas\s+([\w$&]+)\s*$', item, re.IGNORECASE)
        if am:
            col_alias = am.group(1).upper(); expr = item[:am.start()].strip()
        else:
            parts = item.rsplit(None, 1)
            col_alias = parts[1].upper() if len(parts)==2 else item.upper()
            expr = parts[0].strip() if len(parts)==2 else item
        dot_m = re.match(r'^([\w$&]+)\.([\w$&]+)$', expr.strip())
        src_alias = dot_m.group(1).upper() if dot_m else arm_alias
        src_col   = dot_m.group(2).upper() if dot_m else expr.strip().upper()
        results.append({'alias': col_alias, 'src_alias': src_alias, 'src_col': src_col,
                        'arm_alias': arm_alias, 'arm_schema': arm_schema, 'arm_table': arm_table})
    return results


def extract_from_info(sql_body):
    alias_map = {}
    fm = re.search(r'\bfrom\b(.*?)(?:\bwhere\b|\bgroup\s+by\b|\border\s+by\b|$)',
                   sql_body, re.IGNORECASE | re.DOTALL)
    if not fm: return alias_map
    from_text = fm.group(1)
    for m in re.finditer(r'([\w$]+)\.([\w$&]+)\s+(?:as\s+)?([\w$]+)', from_text, re.IGNORECASE):
        alias_map[m.group(3).upper()] = {'schema': m.group(1).upper(), 'table': m.group(2).upper()}
    for m in re.finditer(r'([\w$]+)\.([\w$&]+)', from_text, re.IGNORECASE):
        t = m.group(2).upper()
        if t not in alias_map:
            alias_map[t] = {'schema': m.group(1).upper(), 'table': t}
    return alias_map


def extract_where_text(sql_body):
    wm = re.search(r'\bwhere\b(.*?)(?:\b(?:group\s+by|having|order\s+by)\b|$)',
                   sql_body, re.IGNORECASE | re.DOTALL)
    if not wm: return ""
    lines = [l.strip() for l in wm.group(1).strip().split('\n') if l.strip()]
    conditions, current = [], []
    for line in lines:
        if re.match(r'^(and|or)\b', line, re.IGNORECASE) and current:
            conditions.append(' '.join(current)); current = [line]
        else:
            current.append(line)
    if current: conditions.append(' '.join(current))
    if not conditions: return ""
    return "Filter Condition:\n\nwhere \n" + "\n".join(f"  {i}. {c}" for i, c in enumerate(conditions, 1))


def format_transformation(expr):
    expr = re.sub(r'\bcase\b', 'CASE', expr, flags=re.IGNORECASE)
    expr = re.sub(r'\bwhen\b', '\n  WHEN', expr, flags=re.IGNORECASE)
    expr = re.sub(r'\bthen\b', '\n  THEN', expr, flags=re.IGNORECASE)
    expr = re.sub(r'\belse\b', '\n  ELSE', expr, flags=re.IGNORECASE)
    expr = re.sub(r'\bend\b', '\nEND', expr, flags=re.IGNORECASE)
    return f"Transformation:\n\n{re.sub(chr(9)+' +', ' ', expr).strip()}"


def classify_expression(expr, target_col, alias_map):
    ec = expr.strip()
    if re.match(r"^'.*'$", ec) or re.match(r"^[\d.]+$", ec):
        return {'target_col': target_col, 'transformation': f"Constant: {ec}",
                'source_cols': [{'schema':'','table':'','col':ec}], 'is_direct': False, 'is_constant': True}
    if re.match(r'^&&?[\w$&]+$', ec):
        return {'target_col': target_col, 'transformation': f"Input Parameter: {ec}",
                'source_cols': [{'schema':'','table':'','col':ec}], 'is_direct': False, 'is_constant': True}
    neg_m = re.match(r'^-([\w$&]+)\.([\w$&]+)$', ec, re.IGNORECASE)
    if neg_m:
        alias, col = neg_m.group(1).upper(), neg_m.group(2).upper()
        src = alias_map.get(alias, {'schema':'','table':alias})
        return {'target_col': target_col, 'transformation': f"Transformation:\n\n-{alias}.{col}",
                'source_cols': [{'schema':src['schema'],'table':src['table'],'col':col}],
                'is_direct': False, 'is_constant': False}
    dm = re.match(r'^([\w$&]+)\.([\w$&]+)$', ec, re.IGNORECASE)
    if dm:
        alias, col = dm.group(1).upper(), dm.group(2).upper()
        src = alias_map.get(alias, {'schema':'','table':alias})
        return {'target_col': target_col, 'transformation': 'No Transformation',
                'source_cols': [{'schema':src['schema'],'table':src['table'],'col':col}],
                'is_direct': True, 'is_constant': False}
    if re.match(r'^[\w$&]+$', ec, re.IGNORECASE):
        dsrc = next(iter(alias_map.values()), {'schema':'','table':''})
        return {'target_col': target_col, 'transformation': 'No Transformation',
                'source_cols': [{'schema':dsrc['schema'],'table':dsrc['table'],'col':ec.upper()}],
                'is_direct': True, 'is_constant': False}
    source_cols, seen = [], set()
    for alias, col in re.findall(r'\b([\w$&]+)\.([\w$&]+)\b', ec):
        key = (alias.upper(), col.upper())
        if key in seen: continue
        seen.add(key)
        src = alias_map.get(alias.upper(), {'schema':'','table':alias.upper()})
        source_cols.append({'schema':src['schema'],'table':src['table'],'col':col.upper()})
    return {'target_col': target_col, 'transformation': format_transformation(ec),
            'source_cols': source_cols or [{'schema':'','table':'','col':'<manual entry>'}],
            'is_direct': False, 'is_constant': False}


def make_row(ts, tt, tc, ss, st_, sc, transformation, filename):
    return {'TARGET HOST':'Oracle','TARGET DATABASE':None,'TARGET SCHEMA':ts,
            'TARGET TABLE NAME':tt,'TARGET COLUMN NAME':tc,
            'SOURCE HOST':'Oracle','Source Database':None,'SOURCE SCHEMA':ss,
            'SOURCE TABLE NAME':st_,'SOURCE COLUMN NAME':sc,
            'TRANSFORMATION/CALCULATION':transformation,
            'JOB  TYPE':'Sql Script','JOB  NAME':filename,'JOB LOCATION':None}


def extract_projections(inner_sql, alias_map):
    sel_m = re.search(r'\bselect\b(.*?)\bfrom\b', inner_sql, re.IGNORECASE | re.DOTALL)
    if not sel_m: return []
    projs = []
    for item in split_top_level(sel_m.group(1).strip(), ','):
        item = item.strip()
        if not item: continue
        am = re.search(r'\bas\s+([\w$&]+)\s*$', item, re.IGNORECASE)
        if am:
            target_col = am.group(1).upper(); expr = item[:am.start()].strip()
        else:
            parts = item.rsplit(None, 1)
            target_col = parts[1].upper() if len(parts)==2 else item.upper()
            expr = parts[0].strip() if len(parts)==2 else item
        projs.append(classify_expression(expr, target_col, alias_map))
    return projs


def process_block(block, filename):
    rows = []
    ts, tt, inner_sql = block['target_schema'], block['target_table'], block['inner_sql']

    # SELECT * FROM (FINA_problem_06 pattern)
    if re.match(r'\s*select\s+\*\s+from\b', inner_sql, re.IGNORECASE):
        src_m = re.search(r'\bfrom\s+([\w$]+)\.([\w$&]+)\b', inner_sql, re.IGNORECASE)
        ss = src_m.group(1).upper() if src_m else ''
        st_ = src_m.group(2).upper() if src_m else ''
        ft = extract_where_text(inner_sql)
        tr = "No Transformation" + ("\n\n" + ft if ft else "")
        rows.append(make_row(ts, tt, '*', ss, st_, '*', tr, filename))
        return rows

    # UNION-FROM pattern (FINA_invent_06)
    is_union, arms, subq_alias, join_conds = detect_union_from(inner_sql)
    if is_union:
        arm_col_lists = [parse_union_arm(arm) for arm in arms]
        union_lookup = {}
        for acl in arm_col_lists:
            for ac in acl:
                union_lookup.setdefault(ac['alias'], []).append(ac)

        outer_alias_map = extract_from_info(inner_sql)
        outer_sel = re.search(r'\bselect\b(.*?)\bfrom\b', inner_sql, re.IGNORECASE | re.DOTALL)
        if not outer_sel: return rows

        for item in split_top_level(outer_sel.group(1).strip(), ','):
            item = item.strip()
            if not item: continue
            am = re.search(r'\bas\s+([\w$&]+)\s*$', item, re.IGNORECASE)
            if am:
                target_col = am.group(1).upper(); expr = item[:am.start()].strip()
            else:
                parts = item.rsplit(None, 1)
                target_col = parts[1].upper() if len(parts)==2 else item.upper()
                expr = parts[0].strip() if len(parts)==2 else item

            dot_m = re.match(r'^([\w$&]+)\.([\w$&]+)$', expr.strip(), re.IGNORECASE)

            if dot_m and dot_m.group(1).upper() == subq_alias:
                outer_col = dot_m.group(2).upper()
                arm_entries = union_lookup.get(outer_col, [])
                if arm_entries:
                    union_lines = [
                        f"{ac['src_alias']}.{ac['src_col']}"
                        f"(from {ac['arm_schema']}.{ac['arm_table']}) as {ac['arm_alias']}"
                        for ac in arm_entries
                    ]
                    tr = "Transformation:\n" + "\nUNION\n".join(union_lines)
                    if join_conds: tr += "\n\nJoin Condition:\n" + join_conds
                    for ac in arm_entries:
                        rows.append(make_row(ts, tt, target_col,
                                             ac['arm_schema'], ac['arm_table'], ac['src_col'], tr, filename))
                else:
                    tr = f"Transformation:\n{expr}"
                    if join_conds: tr += "\n\nJoin Condition:\n" + join_conds
                    rows.append(make_row(ts, tt, target_col, '', '', '<manual entry>', tr, filename))
            else:
                proj = classify_expression(expr, target_col, outer_alias_map)
                tr = proj['transformation']
                if join_conds: tr += "\n\nJoin Condition:\n" + join_conds
                if proj['is_direct'] or proj.get('is_constant'):
                    sc = proj['source_cols'][0]
                    rows.append(make_row(ts, tt, target_col, sc['schema'], sc['table'], sc['col'], tr, filename))
                else:
                    primary = proj['source_cols'][0] if proj['source_cols'] else {'schema':'','table':'','col':''}
                    rows.append(make_row(ts, tt, target_col, primary['schema'], primary['table'], '<manual entry>', tr, filename))
                    for sc in proj['source_cols']:
                        rows.append(make_row(ts, tt, target_col, sc['schema'], sc['table'], sc['col'], tr, filename))
        return rows

    # Standard FROM (simple + optional JOINs)
    alias_map = extract_from_info(inner_sql)
    ft = extract_where_text(inner_sql)
    jt = extract_join_clauses(inner_sql)
    for proj in extract_projections(inner_sql, alias_map):
        tc = proj['target_col']
        tr = proj['transformation']
        extra = []
        if jt: extra.append("Join Condition:\n" + jt)
        if ft: extra.append(ft)
        if extra: tr += "\n\n" + "\n\n".join(extra)
        if proj['is_direct'] or proj.get('is_constant'):
            sc = proj['source_cols'][0]
            rows.append(make_row(ts, tt, tc, sc['schema'], sc['table'], sc['col'], tr, filename))
        else:
            primary = proj['source_cols'][0] if proj['source_cols'] else {'schema':'','table':'','col':''}
            rows.append(make_row(ts, tt, tc, primary['schema'], primary['table'], '<manual entry>', tr, filename))
            for sc in proj['source_cols']:
                rows.append(make_row(ts, tt, tc, sc['schema'], sc['table'], sc['col'], tr, filename))
    return rows


def extract_lineage(sql, filename):
    cleaned = clean_sql(sql)
    blocks  = extract_create_blocks(cleaned)
    st.write(f"Detected **{len(blocks)}** CREATE TABLE blocks")
    all_rows = []
    for block in blocks:
        st.write(f"→ Processing: **{block['target_schema']}.{block['target_table']}**")
        all_rows.extend(process_block(block, filename))
    return pd.DataFrame(all_rows)


if st.button("Generate Documentation"):
    if sql_input.strip():
        df = extract_lineage(sql_input, sql_filename)
        if not df.empty:
            st.success(f"✅ Documentation Generated — {len(df)} rows")
            st.dataframe(df)
            output_file = "lineage_documentation.xlsx"
            with pd.ExcelWriter(output_file, engine='openpyxl') as writer:
                df.to_excel(writer, sheet_name='Lineage-Column Level', index=False)
                ws = writer.sheets['Lineage-Column Level']
                for col_cells in ws.columns:
                    max_len = max((len(str(c.value)) if c.value else 0) for c in col_cells)
                    ws.column_dimensions[col_cells[0].column_letter].width = min(max_len + 4, 60)
            with open(output_file, "rb") as f:
                st.download_button("⬇️ Download Excel", f, "lineage_documentation.xlsx",
                                   "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        else:
            st.warning("No output generated — check your SQL contains CREATE TABLE ... AS blocks")
    else:
        st.warning("Please paste SQL")

st.write("App loaded successfully")