"""
Para instalar librerias necesarias se puede crear un ambiente para esta tarea:
conda create -n precip_accum --override-channels -c conda-forge \
  python=3.11 numpy pandas xarray dask rasterio netcdf4 matplotlib \
  requests beautifulsoup4 gdal

Una vez creado:
conda activate precip_accum
python run_accum.py
"""
"""Read IMERG GeoTIFF and accumulate precipitation.

Dependencies: numpy pandas xarray dask[array] rasterio netCDF4 matplotlib.
All internal times are UTC, stored as timezone-naive datetime64 values.
No spatial interpolation, aggregation or weighting is performed.

Example:
    raw = read_imerg(sorted(Path('imerg').glob('*.tif')), frequency_minutes=30)
    mm = to_interval_mm(raw, units='mm/h', frequency_minutes=30)
    result = accumulate_precipitation(mm, hours=6, frequency_minutes=30)
    save_accumulations(result, 'results/imerg', prefix='imerg_6h')

For original Early GIS, use units='mm', value_scale=0.1, input_kind='interval'.
For original Final GIS rate, use units='mm/h', value_scale=0.1.
For processed TIFFs, check their units; do not apply the original scale twice.
"""
from pathlib import Path
from datetime import datetime, timedelta, timezone
import json
import re

import numpy as np
import pandas as pd
import xarray as xr
import dask.array as da
from dask import delayed

LOCAL_TIMEZONE = timezone(timedelta(hours=-4), name='GMT-04:00')


def _utc(value):
    t = pd.Timestamp(value)
    if pd.isna(t):
        raise ValueError('Invalid timestamp.')
    if t.tzinfo is not None:
        t = t.tz_convert('UTC').tz_localize(None)
    return t


def _step(minutes):
    seconds = float(minutes) * 60
    if not np.isfinite(seconds) or seconds <= 0 or not np.isclose(seconds, round(seconds)):
        raise ValueError('frequency_minutes must be positive, with whole seconds.')
    return pd.Timedelta(seconds=int(round(seconds)))


def _paths(paths):
    if isinstance(paths, (str, Path)):
        paths = [paths]
    result = [Path(p) for p in paths]
    if not result or not all(p.is_file() for p in result):
        raise ValueError('Supply one or more existing files.')
    return result


def _sort_time(data):
    data = data.sortby('time')
    times = pd.DatetimeIndex(data.time.values).as_unit('ns')
    data = data.assign_coords(time=times)
    if times.has_duplicates or times.hasnans:
        raise ValueError('Duplicate or invalid timestamps. Use one product/cycle at a time.')
    return data


def subset_region(data, bbox=None):
    """Select native cells by center, without regridding. bbox=(W,S,E,N)."""
    if bbox is None:
        return data
    west, south, east, north = map(float, bbox)
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise ValueError('bbox must be (west, south, east, north), without dateline crossing.')
    lat, lon = data.latitude, data.longitude
    if lat.ndim == lon.ndim == 1:
        iy = np.where((lat.values >= south) & (lat.values <= north))[0]
        ix = np.where((lon.values >= west) & (lon.values <= east))[0]
        if not len(iy) or not len(ix):
            raise ValueError('No cell centers fall inside bbox.')
        return data.isel(y=iy, x=ix)
    mask = (lat >= south) & (lat <= north) & (lon >= west) & (lon <= east)
    values = np.asarray(mask)
    iy, ix = np.where(values.any(axis=1))[0], np.where(values.any(axis=0))[0]
    if not len(iy) or not len(ix):
        raise ValueError('No cell centers fall inside bbox.')
    selected = data.isel(y=slice(iy[0], iy[-1]+1), x=slice(ix[0], ix[-1]+1))
    return selected.where(mask.isel(y=slice(iy[0], iy[-1]+1), x=slice(ix[0], ix[-1]+1)))


def _read_tiff(path, nodata_value=None):
    import rasterio
    with rasterio.open(path) as src:
        a = src.read(1, masked=True).astype('float32').filled(np.nan)
        if nodata_value is not None:
            a[a == nodata_value] = np.nan
        return a


def read_imerg(paths, frequency_minutes=30, timestamp_position='end',
               time_regex=r'(\d{12})(?!\d)', time_format='%Y%m%d%H%M', bbox=None, nodata_value=None):
    """Read one IMERG TIFF series lazily; retain stored values and native grid.

    Processed toolkit TIFFs use the tag timestamp_utc (interval end).
    Original NASA filenames YYYYMMDD-SHHMMSS-EHHMMSS encode interval start.
    Otherwise, time_regex/time_format and timestamp_position parse filenames.
    Units and scale are supplied separately to to_interval_mm().
    """
    import rasterio
    step = _step(frequency_minutes)
    arrays, times, first = [], [], None
    for path in _paths(paths):
        with rasterio.open(path) as src:
            if src.count != 1 or src.crs is None:
                raise ValueError('IMERG input must have one georeferenced band.')
            if src.crs.to_epsg() != 4326 or src.transform.b or src.transform.d:
                raise ValueError('This IMERG reader requires an unrotated EPSG:4326 grid.')
            key = (src.shape, src.crs.to_wkt(), tuple(src.transform))
            if first is None:
                first = key
                tr, shape, tags = src.transform, src.shape, src.tags()
            elif key != first:
                raise ValueError('Input TIFF grids differ; no automatic regridding is performed.')
            info = src.tags()
            nasa = re.search(r'(\d{8})-S(\d{6})-E\d{6}', path.name)
            if 'timestamp_utc' in info:
                end = _utc(info['timestamp_utc'])
            elif nasa:
                end = _utc(datetime.strptime(''.join(nasa.groups()), '%Y%m%d%H%M%S')) + step
            else:
                match = re.search(time_regex, path.name)
                if not match:
                    raise ValueError(f'Cannot parse timestamp: {path.name}')
                end = _utc(datetime.strptime(match.group(1), time_format))
                if timestamp_position == 'start':
                    end += step
                elif timestamp_position != 'end':
                    raise ValueError('timestamp_position must be start or end.')
            times.append(end)
            arrays.append(da.from_delayed(delayed(_read_tiff)(str(path), nodata_value), shape=src.shape, dtype='float32'))
    lat = tr.f + (np.arange(shape[0]) + .5) * tr.e
    lon = tr.c + (np.arange(shape[1]) + .5) * tr.a
    result = xr.DataArray(da.stack(arrays), dims=('time','y','x'),
        coords={'time':pd.DatetimeIndex(times), 'latitude':('y',lat), 'longitude':('x',lon)},
        name='precipitation', attrs={'product':'IMERG', 'units':tags.get('units','not embedded'),
        'source_units':tags.get('source_units','consult product documentation'), 'native_kind':'unspecified'})
    return subset_region(_sort_time(result), bbox)


def _units(units,frequency_minutes):
    unit=str(units).lower().replace(' ','').replace('²','2').replace('**','').replace('^','')
    unit={'kgm-2':'kg/m2','kgm-2s-1':'kg/m2/s','mmh-1':'mm/h','mmhr-1':'mm/h','mm/hr':'mm/h'}.get(unit,unit)
    hours=float(frequency_minutes)/60
    rates={'mm/h':hours,'mm/day':hours/24,'mm/s':hours*3600,'m/s':hours*3600*1000,'kg/m2/s':hours*3600}
    amounts={'mm':1.,'m':1000.,'kg/m2':1.}
    if unit in rates:
        return 'rate',rates[unit]
    if unit in amounts:
        return 'amount',amounts[unit]
    match=re.fullmatch(r'mm/(\d+(?:\.\d+)?)(min|h)',unit)
    if match:
        duration=float(match[1])*(60 if match[2]=='h' else 1)
        if not np.isclose(duration,float(frequency_minutes)):
            raise ValueError('Interval units and frequency_minutes disagree.')
        return 'amount',1.
    raise ValueError('Unsupported units. Use mm/h, mm, mm/30min, kg/m2, m, mm/day, mm/s, m/s or kg/m2/s.')


def to_interval_mm(data,units,frequency_minutes,input_kind='auto',value_scale=1.,value_offset=0.,negative_tolerance_mm=1e-5):
    """Convert a time series to mm per nonoverlapping input interval.

    input_kind: auto, rate, interval, cumulative, grib_accumulation.
    Cumulative counters require an initial baseline; no initial zero is assumed.
    Original NASA GIS scale is normally 0.1; prepared files normally use 1.
    GFS accumulation bounds determine whether fields must be differenced.
    """
    step=_step(frequency_minutes);data=_sort_time(data)
    if not np.isfinite(value_scale) or value_scale<=0 or not np.isfinite(value_offset):
        raise ValueError('Use a positive finite scale and a finite offset.')
    quantity,factor=_units(units,frequency_minutes)
    if input_kind=='auto':
        input_kind=data.attrs.get('native_kind','unspecified')
        if input_kind=='unspecified':input_kind='rate' if quantity=='rate' else 'interval'
    if input_kind not in ['rate','interval','cumulative','grib_accumulation']:
        raise ValueError('Invalid input_kind.')
    if (input_kind=='rate') != (quantity=='rate'):
        raise ValueError('The units and input_kind are inconsistent.')
    raw=data.astype('float64')*value_scale+value_offset
    times=pd.DatetimeIndex(data.time.values)
    if input_kind in ['rate','interval']:
        result=raw*factor
        interval_starts=times-step
    elif input_kind=='cumulative':
        if len(times)<2:raise ValueError('Cumulative input needs at least two times, including a baseline.')
        result=raw.diff('time',label='upper')*factor
        contiguous=np.diff(times.asi8)==step.value
        result=result.where(xr.DataArray(contiguous,dims='time',coords={'time':result.time}))
        times=times[1:];interval_starts=times-step
    else:
        if 'interval_start' not in data.coords:
            raise ValueError('GRIB accumulation bounds are missing.')
        starts=pd.DatetimeIndex(data.interval_start.values)
        lookup={(int(s.value),int(t.value)):i for i,(s,t) in enumerate(zip(starts,times))}
        pieces=[]
        for i,(start,end) in enumerate(zip(starts,times)):
            if end-start==step:
                piece=raw.isel(time=i,drop=True)
            else:
                key=(int(start.value),int((end-step).value))
                if key not in lookup:
                    raise ValueError(f'Missing preceding GFS accumulation for {end}. Supply earlier forecast steps or matching frequency.')
                piece=raw.isel(time=i,drop=True)-raw.isel(time=lookup[key],drop=True)
            pieces.append(piece*factor)
        result=xr.concat(pieces,dim=pd.DatetimeIndex(times,name='time'))
        interval_starts=times-step
    minimum=float(result.min(skipna=True).compute())
    if minimum < -negative_tolerance_mm:
        raise ValueError('Negative interval precipitation: inspect units, resets, cycles or bucket counters; values were not set to zero.')
    result=result.clip(min=0)
    result=result.assign_coords(interval_start=('time',interval_starts))
    if len(times)>1 and np.any((times.asi8-times.asi8[0])%step.value):
        raise ValueError('Timestamps do not align with the declared frequency.')
    complete=pd.date_range(times[0],times[-1],freq=step)
    result=result.reindex(time=complete)
    result=result.assign_coords(interval_start=('time',complete-step))
    result.name='interval_precipitation_mm'
    result.attrs={'units':'mm','representation':'interval_amount','frequency_minutes':float(frequency_minutes),
                  'input_units':str(units),'input_kind':input_kind,'value_scale':float(value_scale),
                  'product':data.attrs.get('product','unspecified')}
    return result


def _require_intervals(data):
    if data.attrs.get('representation')!='interval_amount' or data.attrs.get('units')!='mm':
        raise ValueError('First call to_interval_mm(); these functions require mm per input interval.')


def accumulate_precipitation(interval_mm,hours,frequency_minutes=None,start=None,end=None):
    """Sum consecutive fixed windows of `hours`, without spatial processing.

    By default windows start at the beginning of the first input interval.
    Optional start/end are UTC. Final partial windows are excluded and reported.
    Missing intervals/pixels remain NaN; coverage is reported, never rescaled.
    """
    _require_intervals(interval_mm)
    minutes=frequency_minutes if frequency_minutes is not None else interval_mm.attrs['frequency_minutes']
    step=_step(minutes)
    if not np.isclose(float(minutes),float(interval_mm.attrs['frequency_minutes'])):
        raise ValueError('Use the same frequency used in to_interval_mm().')
    duration=pd.Timedelta(hours=float(hours));ratio=duration/step
    if not np.isfinite(ratio) or ratio<1 or not np.isclose(ratio,round(ratio)):
        raise ValueError('hours must contain a whole number of input intervals.')
    n=int(round(ratio));times=pd.DatetimeIndex(interval_mm.time.values)
    origin=_utc(start) if start is not None else times[0]-step
    stop=_utc(end) if end is not None else times[-1]
    if stop<=origin or (times[0]-origin)%step or (stop-origin)%step:
        raise ValueError('Window bounds must align with input intervals and have positive duration.')
    count=int((stop-origin)//duration)
    if count<1:raise ValueError('The requested period does not contain one complete accumulation window.')
    totals,coverages,starts,ends=[],[],[],[]
    for i in range(count):
        a=origin+i*duration;b=a+duration
        expected=pd.date_range(a+step,b,freq=step)
        block=interval_mm.reindex(time=expected)
        coverage=100*block.notnull().sum('time')/n
        total=block.sum('time',skipna=False).where(coverage==100)
        totals.append(total);coverages.append(coverage);starts.append(a);ends.append(b)
    axis=pd.DatetimeIndex(ends,name='window_end')
    total=xr.concat(totals,dim=axis);coverage=xr.concat(coverages,dim=axis)
    result=xr.Dataset({'accumulation_mm':total,'coverage_pct':coverage},
        coords={'window_start':('window_end',pd.DatetimeIndex(starts))})
    # Interval-specific coordinates are not meaningful on accumulated fields.
    if 'interval_start' in result.coords:result=result.drop_vars('interval_start')
    result.accumulation_mm.attrs={'units':'mm','long_name':f'Precipitation accumulated over {hours:g} hours'}
    result.coverage_pct.attrs={'units':'%','long_name':'Temporal coverage per cell'}
    result.attrs={'accumulation_hours':float(hours),'frequency_minutes':float(minutes),'window_alignment':'fixed windows starting at requested start or first interval start',
                  'partial_final_window_hours':float((stop-(origin+count*duration))/pd.Timedelta(hours=1)),
                  'spatial_processing':'none','missing_policy':'NaN for any incomplete cell; no zero filling or extrapolation'}
    return result


def plot_accumulation(result,window=0,cmap='rainbow',vmin=0,vmax=None):
    """Plot one accumulated field on its native coordinates; return the figure."""
    import matplotlib.pyplot as plt
    field=result.accumulation_mm.isel(window_end=window).compute()
    values=np.asarray(field)
    if not np.isfinite(values).any():
        raise ValueError('This window has no temporally complete cells; inspect coverage_pct.')
    fig,ax=plt.subplots(figsize=(9,5),layout='constrained')
    colors=plt.get_cmap(cmap).with_extremes(bad='white')
    image=ax.pcolormesh(field.longitude,field.latitude,np.ma.masked_invalid(values),shading='auto',cmap=colors,vmin=vmin,vmax=vmax)
    first=pd.Timestamp(result.window_start.values[window]);last=pd.Timestamp(result.window_end.values[window])
    ax.set(title=f'{first:%Y-%m-%d %H:%M} to {last:%Y-%m-%d %H:%M} UTC',xlabel='Longitude (degrees)',ylabel='Latitude (degrees)')
    fig.colorbar(image,ax=ax,label='Accumulated precipitation (mm)')
    return fig


def _sample_imerg_on_pixel_id_map(result,pixel_id_map):
    points=pd.read_csv(pixel_id_map)
    required=['ID','lat','lon']
    missing=[column for column in required if column not in points.columns]
    if missing:
        raise ValueError(f'Pixel ID map is missing columns: {missing}')
    if points.empty or points['ID'].isna().any() or points['ID'].duplicated().any():
        raise ValueError('Pixel ID map must contain unique, non-empty IDs.')
    for coordinate in ['lat','lon']:
        points[coordinate]=pd.to_numeric(points[coordinate],errors='raise')
        if not np.isfinite(points[coordinate]).all():
            raise ValueError(f'Pixel ID map contains invalid {coordinate} coordinates.')

    source=result.swap_dims({'y':'latitude','x':'longitude'})
    for coordinate,target in [('latitude',points['lat']),('longitude',points['lon'])]:
        values=source[coordinate].values
        index=pd.Index(values)
        if values.ndim!=1 or not (index.is_monotonic_increasing or index.is_monotonic_decreasing):
            raise ValueError(f'IMERG {coordinate} coordinates must be one-dimensional and monotonic.')
        if target.min()<values.min() or target.max()>values.max():
            raise ValueError(f'Pixel ID map {coordinate} coordinates extend beyond the IMERG grid.')

    sampled=source.sel(
        latitude=xr.DataArray(points['lat'].to_numpy(),dims='pixel_id'),
        longitude=xr.DataArray(points['lon'].to_numpy(),dims='pixel_id'),
        method='nearest',
    ).drop_vars(['latitude','longitude'])
    sampled=sampled.assign_coords(
        ID=('pixel_id',points['ID'].to_numpy()),
        lat=('pixel_id',points['lat'].to_numpy()),
        lon=('pixel_id',points['lon'].to_numpy()),
    )
    sampled['lat'].attrs={'standard_name':'latitude','units':'degrees_north'}
    sampled['lon'].attrs={'standard_name':'longitude','units':'degrees_east'}
    sampled.attrs={
        **sampled.attrs,
        'spatial_processing':'Nearest IMERG value assigned to each pixel_id_map point',
        'pixel_id_map':str(pixel_id_map),
    }
    return sampled


def save_accumulations(result,output_dir,prefix='precipitation',save_figures=False,pixel_id_map=None,local_timezone=LOCAL_TIMEZONE):
    """Export one NetCDF for all windows, optional PNGs, grid values CSV and settings JSON."""
    output=Path(output_dir);output.mkdir(parents=True,exist_ok=True)
    summary_rows=[]
    grid_points_dfs=[]
    target=output/(prefix+'.nc')
    if pixel_id_map is not None:
        export_result=_sample_imerg_on_pixel_id_map(result,pixel_id_map)
    else:
        export_result=result
    window_starts=pd.DatetimeIndex(export_result.window_start.values)
    window_ends=pd.DatetimeIndex(export_result.window_end.values)
    local_starts=[pd.Timestamp(value).tz_localize('UTC').tz_convert(local_timezone).isoformat() for value in window_starts]
    local_ends=[pd.Timestamp(value).tz_localize('UTC').tz_convert(local_timezone).isoformat() for value in window_ends]
    export_result=export_result.assign_coords(
        window_start_local=('window_end',local_starts),
        window_end_local=('window_end',local_ends),
    )
    export_result.attrs={**export_result.attrs,'local_timezone':str(local_timezone)}
    export_result.to_netcdf(
        target,
        engine='netcdf4',
        encoding={
            'accumulation_mm':{'dtype':'float32','zlib':True,'complevel':4,'_FillValue':-9999.},
            'coverage_pct':{'dtype':'float32','zlib':True,'complevel':4},
        },
    )
    written=[target]
    for i in range(result.sizes['window_end']):
        field=export_result.isel(window_end=slice(i,i+1)).compute()
        start=pd.Timestamp(field.window_start.values[0]);end=pd.Timestamp(field.window_end.values[0])
        stem=f'{prefix}.{start:%Y%m%d%H%M}_{end:%Y%m%d%H%M}'
        
        # Convert 2D spatial grid values into a flat DataFrame for this window
        df_grid = field.accumulation_mm.to_dataframe().reset_index()
        df_grid['start_UTC'] = str(start)
        df_grid['end_UTC'] = str(end)
        df_grid['start_local'] = start.tz_localize('UTC').tz_convert(local_timezone).isoformat()
        df_grid['end_local'] = end.tz_localize('UTC').tz_convert(local_timezone).isoformat()
        df_grid['accumulation_hours'] = result.attrs['accumulation_hours']
        if pixel_id_map is not None:
            df_grid['lat']=df_grid['lat'].map(lambda value: f'{value:.8f}')
            df_grid['lon']=df_grid['lon'].map(lambda value: f'{value:.8f}')
        # Clean up unnecessary coordinates if they exist
        for col in ['window_end', 'window_start']:
            if col in df_grid.columns:
                df_grid = df_grid.drop(columns=[col])
        
        # Reorder columns to make it readable
        spatial_columns=['ID','lat','lon'] if pixel_id_map is not None else ['latitude','longitude']
        cols = ['start_UTC','end_UTC','start_local','end_local','accumulation_hours']+spatial_columns+['accumulation_mm']
        # Ensure we only keep columns that are present
        cols = [c for c in cols if c in df_grid.columns]
        df_grid = df_grid[cols]
        grid_points_dfs.append(df_grid)
        
        a=field.accumulation_mm.values
        finite=a[np.isfinite(a)]
        summary_rows.append({'start_UTC':str(start),'end_UTC':str(end),
                             'start_local':start.tz_localize('UTC').tz_convert(local_timezone).isoformat(),
                             'end_local':end.tz_localize('UTC').tz_convert(local_timezone).isoformat(),
                             'hours':result.attrs['accumulation_hours'],
                             'complete_cells':int(finite.size),'grid_cells':int(a.size),
                             'minimum_mm':float(finite.min()) if finite.size else np.nan,
                             'maximum_mm':float(finite.max()) if finite.size else np.nan,'netcdf_file':target.name})
        if save_figures and finite.size:
            import matplotlib.pyplot as plt
            fig=plot_accumulation(result,i);fig.savefig(output/(stem+'.png'),dpi=160);plt.close(fig)
            
    # Save the detailed grid points to a CSV
    if grid_points_dfs:
        # grid_filename=f"{prefix}_{result.attrs['accumulation_hours']:g}hours.grid_values.csv"
        grid_filename=f"{prefix}.grid_values.csv"
        pd.concat(grid_points_dfs, ignore_index=True).to_csv(output/grid_filename, index=False)
        
    pd.DataFrame(summary_rows).to_csv(output/(prefix+'.summary.csv'),index=False)
    (output/(prefix+'.settings.json')).write_text(json.dumps(export_result.attrs,indent=2))
    return written

if __name__=='__main__':
    print('Import this module and call read_imerg, to_interval_mm,')
    print('accumulate_precipitation, plot_accumulation or save_accumulations.')
