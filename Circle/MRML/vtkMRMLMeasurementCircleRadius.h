/*==============================================================================

  Copyright (c) The Intervention Centre
  Oslo University Hospital, Oslo, Norway. All Rights Reserved.

  See COPYRIGHT.txt
  or http://www.slicer.org/copyright/copyright.txt for details.

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

==============================================================================*/

#ifndef __vtkMRMLMeasurementCircleRadius_h
#define __vtkMRMLMeasurementCircleRadius_h

// MRML includes
#include <vtkMRMLMeasurement.h>

#include "vtkSlicerCircleModuleMRMLExport.h"

/// \brief Measurement class calculating a vtkMRMLMarkupsCircleNode's radius (distance
/// between its 2 control points). Mirrors vtkMRMLMeasurementShape::ComputeSphere()'s
/// radius branch (SlicerExtraMarkups) so the generic Markups measurement/label pipeline
/// populates the representation's inherited TextActor automatically.
class VTK_SLICER_CIRCLE_MODULE_MRML_EXPORT vtkMRMLMeasurementCircleRadius : public vtkMRMLMeasurement
{
public:
  static vtkMRMLMeasurementCircleRadius* New();
  vtkTypeMacro(vtkMRMLMeasurementCircleRadius, vtkMRMLMeasurement);
  void PrintSelf(ostream& os, vtkIndent indent) override;

  VTK_NEWINSTANCE
  vtkMRMLMeasurement* CreateInstance() const override { return vtkMRMLMeasurementCircleRadius::New(); }

  /// Calculate the radius of \sa InputMRMLNode (a vtkMRMLMarkupsCircleNode) and store
  /// the result internally.
  void Compute() override;

protected:
  vtkMRMLMeasurementCircleRadius();
  ~vtkMRMLMeasurementCircleRadius() override;
  vtkMRMLMeasurementCircleRadius(const vtkMRMLMeasurementCircleRadius&);
  void operator=(const vtkMRMLMeasurementCircleRadius&);
};

#endif
