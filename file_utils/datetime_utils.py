from datetime import datetime
from datetime import timedelta

def extract_timestamp(filename):
    """ This function is used in get_gpm_files"""
    date_str = filename.split('.')[4][:8]  
    time_str = filename.split('-')[3][1:]  
    date_time_str = date_str + time_str
    final_datetime = datetime.strptime(date_time_str, '%Y%m%d%H%M%S')+timedelta(minutes=30)
    return final_datetime