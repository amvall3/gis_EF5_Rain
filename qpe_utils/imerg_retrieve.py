import requests               
from bs4 import BeautifulSoup  
import os
import glob
import shutil
import datetime
from datetime import datetime as dt
from datetime import timedelta, timezone
import osgeo.gdal as gdal
from osgeo.gdalconst import GA_ReadOnly
from file_utils.datetime_utils import extract_timestamp

def _ensure_aware_utc(dt_value):
    if dt_value is None:
        return None
    if isinstance(dt_value, datetime.datetime):
        if dt_value.tzinfo is None or dt_value.tzinfo.utcoffset(dt_value) is None:
            return dt_value.replace(tzinfo=timezone.utc)
        return dt_value.astimezone(timezone.utc)
    return dt_value


def retrieve_imerg_files(url, email_gpm, HindCastMode, date):
    if HindCastMode:
        folder = date.strftime('%Y/%m/')
        url_server = url + '/' + folder
    else: 
        folder = date.strftime('%Y/%m/')
        url_server = url + '/' + folder
        
    # Send a GET request to the URL
    try:
        response = requests.get(url_server, auth=(email_gpm, email_gpm), timeout=60)
    except Exception as e:
        print(f"Failed to request IMERG directory listing: {e}")
        return []

    # Check if the request was successful
    if response.status_code != 200:
        print(f"Failed to retrieve the directory listing. Status code: {response.status_code}")
        return []

    # Parse the content of the response with BeautifulSoup
    soup = BeautifulSoup(response.text, 'html.parser')

    # Find all links on the page
    links = soup.find_all('a')

    # Extract file names from the links, guarding against None hrefs
    files = []
    for link in links:
        href = link.get('href')
        if href and href.endswith('30min.tif'):
            files.append(href)
    
    return files 


def _imerg_interval_start(filename):
    try:
        date, start, _ = os.path.basename(filename).split('.')[4].split('-')
        if not start.startswith('S'):
            return None
        return dt.strptime(date + start[1:], '%Y%m%d%H%M%S').replace(tzinfo=timezone.utc)
    except (IndexError, ValueError):
        return None


def get_gpm_files(precipFolder, initial_timestamp, final_timestamp, ppt_server_path, email_gpm, xmin, ymin, xmax, ymax):
    #path server
    server = ppt_server_path
    file_prefix = '3B-HHR-E.MS.MRG.3IMERG.'
    month_listings = {}

    final_date = final_timestamp + timedelta(minutes=30)
    delta_time = datetime.timedelta(minutes=30)
    
    # Loop through dates
    current_date = initial_timestamp
    #acumulador_30M = 0
    
    while (current_date < final_date):
        initial_time_stmp = current_date.strftime('%Y%m%d-S%H%M%S')
        final_time = current_date + timedelta(minutes=29)
        final_time_stmp = final_time.strftime('E%H%M59')
        final_time_gridout = current_date + timedelta(minutes=30)
        folder = current_date.strftime('%Y/%m/')
        
        # #finding accum
        hours = (current_date.hour)
        minutes = (current_date.minute)
    
        # # Calculate the number of minutes since the beginning of the day.
        total_minutes = hours * 60 + minutes
    
        date_stamp = initial_time_stmp + '-' + final_time_stmp + '.' + f"{total_minutes:04}"

        if folder not in month_listings:
            month_listings[folder] = [os.path.basename(f) for f in retrieve_imerg_files(server, email_gpm, True, current_date)]
        matches = [f for f in month_listings[folder] if f.startswith(file_prefix + date_stamp + '.')]
        if not matches:
            raise FileNotFoundError(
                f"IMERG interval is not listed by the server: {final_time_gridout:%Y-%m-%d %H:%M} UTC"
            )
        local_filename = matches[0]
        filename = folder + local_filename

        print('    Downloading ' + final_time_gridout.strftime('%Y-%m-%d %H:%M'))
        try:
            # Download from NASA server
            get_file(filename,server, email_gpm)
            # Process file for domain and to fit EF5
            # Filename has final datestamp as it represents the accumulation upto that point in time
            #TODO: vall3
            # gridOutName = precipFolder+'imerg.qpe.' + final_time_gridout.strftime('%Y%m%d%H%M') + '.30minAccum.tif'
            gridOutName = precipFolder+local_filename
            NewGrid, nx, ny, gt, proj = processIMERG(local_filename, xmin, ymin, xmax, ymax)
            filerm = local_filename
            # Write out processed filename
            WriteGrid(gridOutName, NewGrid, nx, ny, gt, proj)
            os.remove(filerm)
        except Exception as e:
            print(e)
            print(filename)
            raise

        # Advance in time
        current_date = current_date + delta_time


def get_file(filename,server, email_gpm):
    """Download a listed IMERG file and surface HTTP errors before GDAL reads it."""
    url = server + '/' + filename
    response = requests.get(url, auth=(email_gpm, email_gpm), timeout=120)
    response.raise_for_status()
    with open(os.path.basename(filename), 'wb') as output:
        output.write(response.content)


def ReadandWarp(gridFile, xmin, ymin, xmax, ymax):

    #Read grid and warp to domain grid
    #Assumes no reprojection is necessary, and EPSG:4326
    rawGridIn = gdal.Open(gridFile, GA_ReadOnly)

    # Adjust grid
    pre_ds = gdal.Translate('OutTemp.tif', rawGridIn, options="-co COMPRESS=Deflate -a_nodata 29999 -a_ullr -180.0 90.0 180.0 -90.0")

    gt = pre_ds.GetGeoTransform()
    proj = pre_ds.GetProjection()
    nx = pre_ds.GetRasterBand(1).XSize
    ny = pre_ds.GetRasterBand(1).YSize
    NoData = 29999
    pixel_size = gt[1]

    #Warp to model resolution and domain extents
    ds = gdal.Warp('', pre_ds, srcNodata=NoData, srcSRS='EPSG:4326', dstSRS='EPSG:4326', dstNodata='29999', format='VRT', xRes=pixel_size, yRes=-pixel_size, outputBounds=(xmin,ymin,xmax,ymax))

    WarpedGrid = ds.ReadAsArray()
    new_gt = ds.GetGeoTransform()
    new_proj = ds.GetProjection()
    new_nx = ds.GetRasterBand(1).XSize
    new_ny = ds.GetRasterBand(1).YSize

    return WarpedGrid, new_nx, new_ny, new_gt, new_proj


def WriteGrid(gridOutName, dataOut, nx, ny, gt, proj):
    #Writes out a GeoTIFF based on georeference information in RefInfo
    driver = gdal.GetDriverByName('GTiff')
    dst_ds = driver.Create(gridOutName, nx, ny, 1, gdal.GDT_Float32, ['COMPRESS=DEFLATE'])
    dst_ds.SetGeoTransform(gt)
    dst_ds.SetProjection(proj)
    dataOut.shape = (-1, nx)
    dst_ds.GetRasterBand(1).WriteArray(dataOut, 0, 0)
    dst_ds.GetRasterBand(1).SetNoDataValue(-9999.0)
    dst_ds = None

def processIMERG(local_filename,llx, lly ,urx, ury):
    # Process grid
    # Read and subset grid
    NewGrid, nx, ny, gt, proj = ReadandWarp(local_filename,llx, lly, urx, ury)
    # Scale value
    NewGrid = NewGrid*0.1
    return NewGrid, nx, ny, gt, proj

def get_new_precip(current_timestamp, ppt_server_path, precipFolder, email, HindCastMode, qpf_store_path, xmin, ymin, xmax, ymax, system_start_time=None):
    """Function that brings latest IMERG precipitation file into the GeoTIFF precip folder

    Arguments:
        current_timestamp {datetime} -- current time step's timestamp
        netcdf_feed_path {str} -- path to the geoTIFF precip data feed --- el httml
        geotiff_precip_path {str} -- path to the GeoTIFF precip archive -- el folder precip 
        system_start_time {datetime} -- (optional) If provided, IMERG files will be downloaded
            starting from this time instead of the default 24-hour window.
            Used for warmup periods when no model states are available.

    Returns:
        ahead {bool} -- Returns True if the latest GeoTIFF timestamp is agead of the current time step
        gap {bool} -- Returns True if there is a gap larger than 30min between the latest GeoTIFF timestamp and the current time step
        exists {bool} -- Returns True there is a GeoTIFF file in the archive for the current time step
    """
    #Look for the most recent file in precip folder
    #Obtainign the latest time step in the folder
    files_folder = os.listdir(precipFolder)
    tif_files = [f for f in files_folder if "qpe" in f]
    
    #the first hour of nowcast files will be current time - 3.5h
    current_timestamp = _ensure_aware_utc(current_timestamp)
    nowcast_older = current_timestamp - timedelta(hours = 3.5) #This is the first nowcast file to be created 
    
    if tif_files:
        print("    There are IMERG files in the precip folder")
        # Extract the most recent date from files
        latest_date = max(tif_files, key=lambda x: datetime.datetime.strptime(x[10:22], '%Y%m%d%H%M')) #to improve 
        formatted_latest_pptfile = datetime.datetime.strptime(latest_date[10:22], '%Y%m%d%H%M').replace(tzinfo=timezone.utc) #last file on imerg precip
        #if the latest imerg file in folder corresponds to the older nowcast file (current time - 4h)
        if formatted_latest_pptfile < nowcast_older:
            # and if the time difference betwen the current timestep and the latest imerg in folder is less than 30 min.
            if (nowcast_older - formatted_latest_pptfile) <= timedelta(minutes=60):
                print(f"    There are less than 60 min between last imerg file available on folder: {formatted_latest_pptfile} and last imerg file on server: ", nowcast_older-timedelta(minutes=30))
                #List the missing dates between lastest ppt file and current timestep -4h
                missing_dates = []
                # Iterar desde la fecha del archivo más reciente hasta el timestamp actual en intervalos de 30 minutos
                next_timestamp = formatted_latest_pptfile + timedelta(minutes=30)
                while next_timestamp < nowcast_older:
                    missing_dates.append(next_timestamp)
                    next_timestamp += timedelta(minutes=30)
                for date in missing_dates:
                    #Verifying if missing dates are on the GPM server.
                    server_files = retrieve_imerg_files(ppt_server_path, email, HindCastMode, date)
                    timestamps = [extract_timestamp(file).replace(tzinfo=timezone.utc) for file in server_files]
                    if date in timestamps:
                        print("    Downloading the last file of precip data")
                        #downloading the file 
                        date_server = date - timedelta(minutes=30)
                        nowcast_older_server = nowcast_older - timedelta(minutes=60) #this is because get imerg files sums up 30 min
                        get_gpm_files(precipFolder, date_server, nowcast_older_server, ppt_server_path, email, xmin, ymin, xmax, ymax)
                    else:
                        print("    The file required is not available on the IMERG server.")
                        print("    Copying the corresponding file from nowcast store folder")
                        formatted_date = date.strftime('%Y%m%d%H%M')
                        # Look for the filename in qpf store that cointains the 'formatted_timestamp' missing
                        for filename in os.listdir(qpf_store_path):
                            if formatted_date in filename:
                                source_file = os.path.join(qpf_store_path, filename)
                                destination_file = os.path.join(precipFolder, filename)
                                shutil.copy2(source_file, destination_file)
                                print(f"    File '{filename}' was copied in '{precipFolder}'")
                                break
            else: 
                print(f"    There's more than a 60 min gap between latency Imerg: {nowcast_older-timedelta(minutes=30)} and the latest geoTIFF file {formatted_latest_pptfile}")
                print("    Latest Geotiff file available in folder:", formatted_latest_pptfile)
                print("    Last IMERG file to download:", nowcast_older - timedelta(minutes=30))
                #Downloading imerg files between dates
                nowcast_older_server = nowcast_older - timedelta(minutes=60)
                latest_pptfile = formatted_latest_pptfile
                get_gpm_files(precipFolder, latest_pptfile, nowcast_older_server, ppt_server_path, email, xmin, ymin, xmax, ymax)
                
                #List the missing dates between latest ppt file and current timestep
                missing_dates = []
                next_timestamp = formatted_latest_pptfile + timedelta(minutes=30)
                while next_timestamp < nowcast_older:
                    missing_dates.append(next_timestamp)
                    next_timestamp += timedelta(minutes=30)
               
                for date in missing_dates: 
                    #retrieven file names from GPM server
                    server_files = retrieve_imerg_files(ppt_server_path, email, HindCastMode, date)    
                    timestamps = [extract_timestamp(file).replace(tzinfo=timezone.utc) for file in server_files]
                    
                    #Looking for timestaps missing in imerg
                    if date not in timestamps:
                        print(f"    File {date} is missing")
                        print("    Copying the corresponding file from nowcast store folder")
                        formatted_date = date.strftime('%Y%m%d%H%M')
                        # Copying missing file from qpf store folder 
                        for filename in os.listdir(qpf_store_path):
                            if formatted_date in filename:
                                source_file = os.path.join(qpf_store_path, filename)
                                destination_file = os.path.join(precipFolder, filename)
                                shutil.copy2(source_file, destination_file)
                                print(f"    File '{filename}' was copied in '{precipFolder}'")
                                break
                    #if date is in timestaps, file is available.    
    else:
        print("    No '.tif' files found in the precip folder.") 
        #If there is no files in folder, Download the entire chuck of dates 
        interval = timedelta(minutes=30)
        month_start = current_timestamp.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        listing_dates = (current_timestamp, month_start - timedelta(seconds=1))
        listed_files = []
        for listing_date in listing_dates:
            listed_files.extend(retrieve_imerg_files(ppt_server_path, email, HindCastMode, listing_date))

        available_starts = {
            start for filename in listed_files
            if (start := _imerg_interval_start(filename)) is not None
            and start + interval <= current_timestamp
        }
        latest_file_start = next(
            (
                candidate for candidate in sorted(available_starts, reverse=True)
                if all(candidate - interval * offset in available_starts for offset in range(48))
            ),
            None,
        )
        if latest_file_start is None:
            raise RuntimeError(
                'The IMERG listing does not contain 48 consecutive half-hour files; '
                'a complete 24-hour window cannot be downloaded.'
            )

        first_window_start = latest_file_start - interval * 47
        default_initial = first_window_start + interval
        if system_start_time is not None:
            system_start_utc = _ensure_aware_utc(system_start_time)
            # Use the earlier time so the requested warmup period is included.
            initial_time = min(system_start_utc, default_initial)
            if system_start_utc < default_initial:
                print(f"    Using system_start_time for warmup: {initial_time}")
        else:
            initial_time = default_initial
        #Downloading imerg Files
        initial_time_server = initial_time - interval
        latest_download_end = latest_file_start + interval
        print("    Last IMERG file to download:", latest_download_end)
        print("    Initial time to download:", initial_time)
        get_gpm_files(precipFolder, initial_time_server, latest_file_start, ppt_server_path, email, xmin, ymin, xmax, ymax)
        # Check for missing files only in the recent window (not the full warmup period).
        # Warmup files that failed to download can't be recovered from qpf_store,
        # and server_files only lists one month, so checking old dates is pointless.
        recent_check_start = max(initial_time, current_timestamp - timedelta(hours=9.5))
        missing_dates = []
        next_timestamp = recent_check_start + interval

        #retrieving gpm files for the last file that it is supposed to be downloaded.
        date_in_server = latest_file_start
        server_files = retrieve_imerg_files(ppt_server_path, email, HindCastMode, date_in_server)
        # print(f"    Server files: {server_files}")

        while next_timestamp <= latest_download_end:
            missing_dates.append(next_timestamp)
            next_timestamp += interval

        for date in missing_dates:
            timestamps = [
                start + interval for file in server_files
                if (start := _imerg_interval_start(file)) is not None
            ]
            if date not in timestamps:
                print(f"    File {date} is missing")
                print("    Copying the corresponding file from nowcast store folder")
                formatted_date = date.strftime('%Y%m%d%H%M')
                for filename in os.listdir(qpf_store_path):
                    if formatted_date in filename:
                        source_file = os.path.join(qpf_store_path, filename)
                        destination_file = os.path.join(precipFolder, filename)
                        shutil.copy2(source_file, destination_file)
                        print(f"    File '{filename}' was copied in '{precipFolder}'")
                        break

    # --- WARMUP BACKWARD GAP CHECK ---
    # If system_start_time is provided and earlier than the oldest file in the folder,
    # download IMERG files to cover the gap between system_start_time and the oldest file.
    if system_start_time is not None:
        system_start_utc = _ensure_aware_utc(system_start_time)
        tif_files_after = [f for f in os.listdir(precipFolder) if "qpe" in f]
        if tif_files_after:
            earliest_file = min(tif_files_after, key=lambda x: datetime.datetime.strptime(x[10:22], '%Y%m%d%H%M'))
            earliest_dt = datetime.datetime.strptime(earliest_file[10:22], '%Y%m%d%H%M').replace(tzinfo=timezone.utc)
            if earliest_dt > system_start_utc + timedelta(minutes=30):
                print(f"    Downloading older IMERG files for warmup period: {system_start_utc.strftime('%Y-%m-%d %H:%M')} to {earliest_dt.strftime('%Y-%m-%d %H:%M')}")
                warmup_initial = system_start_utc - timedelta(minutes=30)
                warmup_final = earliest_dt - timedelta(minutes=60)
                get_gpm_files(precipFolder, warmup_initial, warmup_final, ppt_server_path, email, xmin, ymin, xmax, ymax)

    # Get a list of all .tif files in the current directory and delete this files
    try:
        tif_files = glob.glob("./*.tif")
        for tif_file in tif_files:
            os.remove(tif_file)
    except:
        print(' ')
